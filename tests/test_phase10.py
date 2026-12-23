"""Phase 10 checks that do not need the game, the database, or a microphone."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
import sys
from pathlib import Path

from telemetry.battle_radio import opening_lap_line, revalidate
from telemetry.live_message_feed import publish_live_message, read_live_messages
from telemetry.prerace_strategy import build_prerace, handoff, validate_game_plan
from telemetry.radio_importance import score_importance
from telemetry.strategy_model import LiveState, StrategyPrior
from telemetry.strategy_sim import (
    COMPOUND_CHANGE_NOT_REQUIRED,
    COMPOUND_CHANGE_REQUIRED,
    _max_stint_wear_pct,
    enumerate_plans,
    plan_wear_cap_pct,
)
from telemetry.prerace_strategy import search_plans
from telemetry.voice_talkback.audio_bus import claim, claim_event
from telemetry.voice_talkback.context import RaceContext
from telemetry.engineer_v2.grounding_enrich import display_lap_time
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.understand import Understanding, understand


def _state() -> LiveState:
    return LiveState(
        session_uid=1,
        lap_number=10,
        softness=1.0,
        track_temperature=30.0,
        tyre_age_at_start=9,
        anchor_ms=80000,
        anchor_age=8,
        anchor_fuel_mid_kg=0,
        slope_ms_per_lap=80,
        slope_prior_ms=80,
        slope_observed_ms=None,
        n_slope_laps=5,
        wear_end_pct=20,
        wear_rate_pct=1.5,
        wear_prior_pct=1.5,
        n_wear_laps=20,
        fuel_end_kg=None,
        fuel_rate_kg=None,
    )


def _prior() -> StrategyPrior:
    return StrategyPrior(None, 80.0, None, 1.5, None, [2, 3, 4, 5], ["Mexico"], 8, 40)


class StrategySearchTests(unittest.TestCase):
    def test_two_stop_search_matches_the_phase5_cost(self) -> None:
        state, prior = _state(), _prior()
        common = dict(
            total_laps=40,
            compounds=[16, 18],
            used_compounds={17},
            max_stops=2,
            pit_loss_ms=20000,
            compound_rule=COMPOUND_CHANGE_NOT_REQUIRED,
            min_stint_laps=3,
        )
        enumerated = enumerate_plans(state, prior, current_compound=17, **common)
        searched = search_plans(state, prior, **common)
        cap = plan_wear_cap_pct()
        self.assertLessEqual(_max_stint_wear_pct(enumerated[0]), cap)
        if _max_stint_wear_pct(searched[0]) <= cap:
            self.assertAlmostEqual(searched[0].total_ms, enumerated[0].total_ms, places=3)
            self.assertEqual(searched[0].stops, enumerated[0].stops)

    def test_a_full_distance_search_scores_one_through_four_stops(self) -> None:
        document = build_prerace(
            {
                "total_laps": 71,
                "start_compound": 17,
                "compounds": [16, 17, 18],
                "slope_ms": 90,
                "wear_rate_pct": 1.4,
                "base_lap_ms": 78000,
                "pit_loss_ms": 20850,
                "set_wear": {16: [0.0], 17: [0.0], 18: [0.0, 0.0]},
                "session_type": 15,
                "track_id": 19,
                "session_uid": "1",
                "track_name": "Mexico",
            },
            _prior(),
        )
        self.assertEqual(document["status"], "ready")
        self.assertFalse(document["operational_promoted"])
        self.assertLess(document["search_ms"], 1000)
        self.assertEqual(document["stop_counts"]["0"], "infeasible")
        for count in ("1", "2", "3", "4"):
            self.assertEqual(document["stop_counts"][count], "scored", count)
        self.assertIn(document["recommended"]["stops"], (1, 2, 3, 4))
        self.assertEqual(document["historical"]["initial_strategies"], "unavailable")
        self.assertEqual(document["game_telemetry"]["full_strategy"], "unavailable")

    def test_four_stops_are_not_offered_when_the_race_is_too_short(self) -> None:
        document = build_prerace(
            {
                "total_laps": 12,
                "start_compound": 17,
                "compounds": [16, 18],
                "slope_ms": 40,
                "wear_rate_pct": 1.0,
                "base_lap_ms": 80000,
                "pit_loss_ms": 20000,
                "set_wear": {16: [0.0], 18: [0.0]},
                "compound_rule": COMPOUND_CHANGE_NOT_REQUIRED,
                "min_stint_laps": 3,
            },
            _prior(),
        )
        self.assertEqual(document["stop_counts"]["4"], "infeasible")
        self.assertNotIn(4, [plan["stops"] for plan in document["plans"]])

    def test_a_second_stint_cannot_use_a_compound_with_no_spare_set(self) -> None:
        state, prior = _state(), _prior()
        plans = search_plans(
            state,
            prior,
            total_laps=30,
            compounds=[16],
            used_compounds={17},
            max_stops=2,
            pit_loss_ms=18000,
            set_wear={16: [0.0]},
            compound_rule=COMPOUND_CHANGE_REQUIRED,
            min_stint_laps=3,
        )
        self.assertTrue(plans)
        self.assertTrue(all(len(plan.stops) == 1 for plan in plans))

    def test_a_missing_race_distance_is_unavailable(self) -> None:
        document = build_prerace({"start_compound": 17, "slope_ms": 10}, _prior())
        self.assertEqual(document["status"], "unavailable")

    def test_handoff_rejects_a_different_starting_compound(self) -> None:
        document = {"recommended": {"stops": 2}, "session": {"session_uid": "9", "total_laps": 71, "start_compound": 17}, "status": "ready"}
        result = handoff(document, {"session_uid": "9", "total_laps": 71, "start_compound": 16})
        self.assertEqual(result["status"], "stale")
        self.assertIn("starting_compound_changed", result["reasons"])
        self.assertFalse(result["operational_promoted"])

    def test_a_missing_udp_identity_is_not_a_different_session(self) -> None:
        document = {
            "recommended": {"stops": 2},
            "session": {"session_uid": "9", "total_laps": 71, "start_compound": 17, "track_id": 19},
            "status": "ready",
        }
        result = handoff(document, {"session_uid": 0, "total_laps": 0, "track_id": -1, "start_compound": None})
        self.assertEqual(result["status"], "not_identified")
        self.assertIn("live_session_not_identified", result["reasons"])
        self.assertNotIn("session_changed", result["reasons"])
        self.assertNotIn("race_distance_changed", result["reasons"])
        self.assertNotIn("matches_live_session", result["reasons"])
        self.assertFalse(result["bound_to_session"])
        self.assertFalse(result["operational_promoted"])

    def test_a_different_provisional_circuit_is_not_a_match(self) -> None:
        document = {
            "recommended": {"stops": 1},
            "session": {"session_uid": None, "total_laps": 71, "start_compound": 17, "track_id": 19, "track_name": "Mexico"},
            "status": "ready",
            "operational_promoted": True,
        }
        result = handoff(
            document,
            {"session_uid": 0, "total_laps": 0, "track_id": -1},
            lifecycle={
                "phase": "pre_race_provisional",
                "user_choice": {"track_id": 17, "track_name": "Austria"},
                "bound_to_session": False,
            },
        )
        self.assertEqual(result["status"], "stale")
        self.assertEqual(result["identity"], "mismatch")
        self.assertIn("provisional_circuit_differs", result["reasons"])
        self.assertFalse(result["bound_to_session"])
        self.assertFalse(result["operational_promoted"])

    def test_a_confirmed_live_session_must_match_the_stored_uid(self) -> None:
        document = {
            "recommended": {"stops": 2},
            "session": {"session_uid": "9", "total_laps": 71, "start_compound": 17, "track_id": 19},
            "status": "ready",
            "operational_promoted": True,
        }
        live = {"session_uid": "9", "total_laps": 71, "start_compound": 17, "track_id": 19}
        lifecycle = {"phase": "live_confirmed", "bound_to_session": False}
        matched = handoff(document, live, lifecycle=lifecycle)
        self.assertEqual(matched["status"], "ready")
        self.assertEqual(matched["identity"], "session_match")
        self.assertIn("matches_live_session", matched["reasons"])
        self.assertFalse(matched["bound_to_session"])
        self.assertFalse(matched["operational_promoted"])
        other = handoff(document, {**live, "session_uid": "8"}, lifecycle=lifecycle)
        self.assertEqual(other["status"], "stale")
        self.assertIn("session_changed", other["reasons"])
        self.assertFalse(other["bound_to_session"])
        self.assertFalse(other["operational_promoted"])

    def test_provisional_track_match_is_not_called_a_live_session(self) -> None:
        document = {
            "recommended": {"stops": 2},
            "session": {"session_uid": None, "total_laps": 71, "start_compound": 17, "track_id": 19, "track_name": "Mexico"},
            "status": "ready",
        }
        result = handoff(
            document,
            {"session_uid": 0, "total_laps": 0, "track_id": -1},
            lifecycle={
                "phase": "pre_race_provisional",
                "user_choice": {"track_id": 19, "track_name": "Mexico"},
                "bound_to_session": False,
            },
        )
        self.assertEqual(result["status"], "provisional")
        self.assertEqual(result["identity"], "provisional_track_match")
        self.assertFalse(result["bound_to_session"])
        self.assertFalse(result["operational_promoted"])
        self.assertNotIn("matches_live_session", result["reasons"])

    def test_handoff_names_a_different_circuit(self) -> None:
        document = {
            "recommended": {"stops": 1},
            "session": {"session_uid": "9", "total_laps": 71, "start_compound": 17, "track_id": 19},
            "status": "ready",
        }
        result = handoff(document, {"session_uid": "9", "total_laps": 71, "start_compound": 17, "track_id": 17})
        self.assertEqual(result["status"], "stale")
        self.assertIn("circuit_mismatch", result["reasons"])
        self.assertFalse(result["operational_promoted"])

    def test_a_manual_game_plan_is_labelled_manual(self) -> None:
        document = build_prerace(
            {
                "total_laps": 30,
                "start_compound": 17,
                "compounds": [16, 18],
                "slope_ms": 50,
                "wear_rate_pct": 1.0,
                "base_lap_ms": 80000,
                "pit_loss_ms": 20000,
                "set_wear": {16: [0.0], 18: [0.0]},
                "compound_rule": COMPOUND_CHANGE_NOT_REQUIRED,
            },
            _prior(),
        )
        checked = validate_game_plan(
            {"name": "Strategy A", "compounds": ["C5"], "pit_laps": [12], "notes": "typed from the MFD"},
            document,
        )
        self.assertTrue(checked["ok"], checked)
        self.assertEqual(checked["source"], "manual")
        self.assertIn("Not read from F1 26", checked["label"])


class RadioReliabilityTests(unittest.TestCase):
    def test_the_same_event_cannot_be_played_twice(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            first = claim_event("evt-1", "logical-1", "browser", path=path)
            second = claim_event("evt-1", "logical-1", "talkback", path=path)
            other_id = claim_event("evt-2", "logical-1", "browser", path=path)
            self.assertTrue(first["granted"])
            self.assertFalse(second["granted"])
            self.assertEqual(second["reason"], "duplicate_event")
            self.assertFalse(other_id["granted"])
            self.assertEqual(other_id["reason"], "duplicate_logical")

    def test_equal_priority_does_not_start_a_second_player(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "owner.json"
            first = claim("browser", 40, 5, path=path)
            second = claim("talkback", 40, 5, path=path)
            self.assertTrue(first["granted"])
            self.assertFalse(second["granted"])

    def test_an_automatic_line_is_not_stored_twice(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "messages.json"
            publish_live_message(lap_number=18, text="Box, box.", action="BOX", kind="lap_radio", session_uid=1, path=path)
            publish_live_message(lap_number=18, text="Box, box.", action="BOX", kind="lap_radio", session_uid=1, path=path)
            self.assertEqual(len(read_live_messages(path)["messages"]), 1)

    def test_a_wheel_to_wheel_gap_is_not_called_out(self) -> None:
        quiet = score_importance(action="STAY_OUT", gap_behind_ms=300, gap_behind_gained_ms=200)
        self.assertNotEqual(quiet["code"], "behind_close")
        spoken = score_importance(action="STAY_OUT", gap_behind_ms=2800, gap_behind_gained_ms=400)
        self.assertEqual(spoken["code"], "behind_close")

    def test_a_queued_gap_call_is_dropped_after_the_place_changes(self) -> None:
        decision = revalidate(
            {"kind": "lap_radio", "action": "STAY_OUT", "context": {"radio_code": "behind_close", "position": 8, "gap_behind_ms": 1500}},
            {"race_state": {"position": 9, "delta_to_car_in_front": 200}, "cars_progress": []},
        )
        self.assertFalse(decision["play"])
        self.assertEqual(decision["reason"], "position_changed")
        critical = revalidate(
            {"kind": "lap_radio", "action": "BOX", "context": {"radio_code": "box", "position": 8}},
            {"race_state": {"position": 9}},
        )
        self.assertTrue(critical["play"])

    def test_opening_lap_uses_the_actual_place_change(self) -> None:
        self.assertIn("Up 3", opening_lap_line(8, 5) or "")
        self.assertIn("lost places", opening_lap_line(5, 8) or "")
        self.assertIn("Clean opening lap", opening_lap_line(7, 7) or "")
        self.assertIsNone(opening_lap_line(None, 7))


class ConversationTests(unittest.TestCase):
    def test_a_named_driver_uses_that_drivers_lap(self) -> None:
        ctx = RaceContext(
            session_live=True,
            field_cars=[
                {"name": "Charles Leclerc", "player": False, "last_lap_time_ms": 81738, "position": 4, "vehicle_idx": 2},
                {"name": "Player", "player": True, "last_lap_time_ms": 83000, "position": 5, "vehicle_idx": 0},
            ],
        )
        spoken = answer_text("What was Leclerc's last lap?", ctx)
        self.assertEqual(spoken.intent, "OPPONENT_LAP")
        self.assertIn(display_lap_time(81738), spoken.text)
        self.assertNotIn("83", spoken.text)

    def test_strategy_questions_read_the_operational_plan(self) -> None:
        ctx = RaceContext(
            session_live=True,
            decision_fresh=True,
            action="STAY_OUT",
            strategy={"available": True, "plan": "lap 22 C4, lap 48 C3", "stops": [{"lap": 22}, {"lap": 48}], "target_lap": 22},
        )
        plan = answer_text("What's our strategy?", ctx)
        self.assertIn("two stops", plan.text)
        count = answer_text("Are we doing a two-stop?", ctx)
        self.assertEqual(count.intent, "STOP_COUNT")
        self.assertTrue(count.text.startswith("Yes."))
        three = answer_text("Can we switch to a three-stop?", ctx)
        self.assertIn("not the operational plan", three.text)

    def test_a_follow_up_keeps_the_previous_comparison(self) -> None:
        previous = Understanding("PIT_PROPOSAL", lap=21)
        parsed = understand("What about lap 23?", previous)
        self.assertEqual(parsed.lap, 23)
        self.assertTrue(parsed.follow_up)
        why = understand("Why two stops instead of three?")
        self.assertEqual(why.intent, "WHY_STOPS")


class WinsoundSerializationTests(unittest.TestCase):
    def test_stop_does_not_call_winsound_while_playback_holds_it(self) -> None:
        if sys.platform != "win32":
            self.skipTest("winsound exists on Windows")
        import types

        depth = {"now": 0, "max": 0}
        gate = threading.Lock()

        def play_sound(_path, _flags):
            with gate:
                depth["now"] += 1
                depth["max"] = max(depth["max"], depth["now"])
            time.sleep(0.05)
            with gate:
                depth["now"] -= 1

        fake = types.ModuleType("winsound")
        fake.PlaySound = play_sound
        fake.SND_FILENAME = 1
        fake.SND_ASYNC = 2
        fake.SND_NODEFAULT = 4
        fake.SND_PURGE = 8
        sys.modules["winsound"] = fake
        from telemetry.voice_talkback.arbiter import WindowsPlayer

        player = WindowsPlayer()
        wav = b"RIFF" + b"\x00" * 80
        worker = threading.Thread(target=lambda: player.play(wav, 0.2))
        worker.start()
        time.sleep(0.02)
        player.stop()
        worker.join(2)
        self.assertEqual(depth["max"], 1)


if __name__ == "__main__":
    unittest.main()
