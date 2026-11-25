"""Build 2.2 Spa live-race defect regressions (pit detection, radio dedup, fallbacks)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

os.environ["F1_PG_ENABLED"] = "0"
os.environ["F1_RADIO_PLANNER"] = "rules"

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.engineer_v2.contract import make_driver_turn_logical_key  # noqa: E402
from telemetry.engineer_v2.radio_sentence import first_complete_sentence  # noqa: E402
from telemetry.engineer_v2.tool_fallback import scrub_engineer_internals  # noqa: E402
from telemetry.lap_stint_reconcile import (  # noqa: E402
    lap_tyres_effective,
    reconcile_snapshots,
    tyre_stop_completed,
)
from telemetry.live_race_engineer import publish_radio  # noqa: E402
from telemetry.new_plan_radio_publish import stop_confirmation_event_id  # noqa: E402
from telemetry.pit_window_radio import advance_window_radio  # noqa: E402
from telemetry.race_state import LapSnapshot  # noqa: E402
from telemetry.voice_talkback.audio_bus import (  # noqa: E402
    claim_event,
    event_claim_block_reason,
    event_claim_owned,
    finish_event,
    note_event_render_authorized,
    note_event_speak_authorized,
)


def _lap(
    n: int,
    *,
    compound: int,
    age: int,
    wear_delta: float,
    pit: bool = False,
    inlap: bool = False,
    had_safety_car: bool = False,
    standing_start: bool = False,
) -> LapSnapshot:
    return LapSnapshot(
        session_uid=1,
        vehicle_idx=21,
        lap_number=n,
        compound_at_start=compound,
        tyre_age_at_start=age,
        wear_delta_avg=wear_delta,
        pit_this_lap=pit,
        is_inlap=inlap,
        stint_id=1,
        lap_in_stint=n,
        had_safety_car=had_safety_car,
        standing_start=standing_start,
    )


class InLapPitDetectionTests(unittest.TestCase):
    def test_wear_dip_alone_does_not_create_stop(self) -> None:
        prev = _lap(5, compound=18, age=6, wear_delta=2.0)
        cur = _lap(6, compound=18, age=7, wear_delta=-1.1)
        fixed = lap_tyres_effective(cur, prev)
        self.assertFalse(fixed.pit_this_lap)
        self.assertFalse(tyre_stop_completed(prev, fixed))

    def test_moderate_wear_without_pit_not_a_stop(self) -> None:
        prev = _lap(5, compound=18, age=6, wear_delta=2.0)
        cur = _lap(6, compound=18, age=7, wear_delta=-6.0)
        self.assertFalse(lap_tyres_effective(cur, prev).pit_this_lap)

    def test_safety_car_wear_dip_without_pit_signal_ignored(self) -> None:
        prev = _lap(12, compound=18, age=4, wear_delta=1.0)
        cur = _lap(13, compound=18, age=5, wear_delta=-1.1, had_safety_car=True)
        self.assertFalse(lap_tyres_effective(cur, prev).pit_this_lap)

    def test_standing_start_wear_dip_ignored(self) -> None:
        prev = _lap(0, compound=18, age=0, wear_delta=0.0)
        cur = _lap(1, compound=18, age=1, wear_delta=-1.5, standing_start=True)
        self.assertFalse(lap_tyres_effective(cur, prev).pit_this_lap)

    def test_pit_flag_without_compound_or_age_change_not_completed(self) -> None:
        prev = _lap(9, compound=18, age=8, wear_delta=2.0)
        cur = _lap(10, compound=18, age=9, wear_delta=-1.0, pit=True)
        self.assertFalse(tyre_stop_completed(prev, cur))

    def test_spa_style_in_lap_stop_on_same_lap_record(self) -> None:
        prev = _lap(9, compound=18, age=8, wear_delta=3.0)
        cur = _lap(10, compound=18, age=9, wear_delta=-49.4, inlap=True)
        telemetry = {
            "tyre_data": {"tyre_compound_actual": 19, "tyre_age_laps": 1},
            "race_state": {"pit_status": 0, "num_pit_stops": 1},
        }
        fixed = lap_tyres_effective(cur, prev, telemetry=telemetry)
        self.assertTrue(fixed.pit_this_lap)
        self.assertTrue(tyre_stop_completed(prev, fixed, telemetry=telemetry))

    def test_no_staying_out_radio_after_confirmed_stop(self) -> None:
        prev = _lap(9, compound=18, age=8, wear_delta=3.0)
        cur = _lap(10, compound=19, age=1, wear_delta=-49.0, pit=True, inlap=True)
        snaps = reconcile_snapshots([prev, cur])
        cur = snaps[-1]
        strategy = {
            "available": True,
            "call": "STAY_OUT",
            "window": {"first_lap": 14, "last_lap": 14, "target_lap": 14},
            "call_reason": "highest score",
        }
        window_state = {"announced": "target", "target": 10, "said_stay": False}
        event, nxt = advance_window_radio(window_state, strategy=strategy, live_lap=11, pitted=cur.pit_this_lap)
        self.assertIsNone(event)
        self.assertNotEqual((nxt or {}).get("announced"), "staying_out")


class StopConfirmationDedupTests(unittest.TestCase):
    def test_distinct_event_ids_per_stop(self) -> None:
        a = stop_confirmation_event_id(session_uid="sess", lap=10, compound=19)
        b = stop_confirmation_event_id(session_uid="sess", lap=20, compound=17)
        self.assertNotEqual(a, b)

    def test_same_owner_retry_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            ident = "evt_idem"
            first = claim_event(ident, "logic", "browser", path=path)
            second = claim_event(ident, "logic", "browser", path=path)
            self.assertTrue(first["granted"])
            self.assertTrue(second["granted"])
            self.assertTrue(second.get("idempotent"))
            self.assertEqual(first["claim_token"], second["claim_token"])
            self.assertEqual(first["grant_epoch"], second["grant_epoch"])

    def test_talkback_cannot_steal_active_browser_claim(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            ident = "evt_steal"
            claim_event(ident, "logic", "browser", path=path)
            other = claim_event(ident, "logic", "talkback", path=path)
            self.assertFalse(other.get("granted"))
            self.assertEqual(other.get("reason"), "duplicate_event")

    def test_stuck_browser_claim_expires_for_system_once(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            ident = "evt_expire"
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=100.0):
                browser = claim_event(ident, "logic", "browser", path=path, dynamic_tts=True)
                self.assertTrue(browser["granted"])
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=109.0):
                retry = claim_event(ident, "logic", "browser", path=path, dynamic_tts=True)
                self.assertFalse(retry.get("granted"))
                self.assertEqual(event_claim_block_reason(ident, "browser", path=path), "expired")
                rescue = claim_event(ident, "logic", "talkback", path=path, dynamic_tts=True)
                self.assertTrue(rescue.get("granted"))
                self.assertNotEqual(rescue["claim_token"], browser["claim_token"])
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=109.5):
                self.assertEqual(event_claim_block_reason(ident, "browser", path=path), "not_owner")
                self.assertIsNone(event_claim_block_reason(ident, "talkback", path=path))
            finish_event(ident, "played", owner="talkback", path=path)
            again = claim_event(ident, "logic", "talkback", path=path, repeat=True)
            self.assertTrue(again.get("granted") or again.get("reason") in {"duplicate_event", None})

    def test_render_and_speak_blocked_on_expired_for_browser(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            ident = "evt_media"
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=100.0):
                claim_event(ident, "logic", "browser", path=path, dynamic_tts=True)
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=109.0):
                claim_event(ident, "logic", "browser", path=path, dynamic_tts=True)
            self.assertEqual(event_claim_block_reason(ident, "browser", path=path), "expired")

    def test_recorded_stuck_claim_is_not_expired_for_system(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            ident = "evt_rec_stuck"
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=100.0):
                claim_event(ident, "logic", "browser", path=path, dynamic_tts=False)
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=109.0):
                rescue = claim_event(ident, "logic", "talkback", path=path)
                self.assertFalse(rescue.get("granted"))
            self.assertIsNone(event_claim_block_reason(ident, "browser", path=path))

    def test_speak_served_blocks_regrant_and_second_speak(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            ident = "evt_served"
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=50.0):
                claim_event(ident, "logic", "browser", path=path, dynamic_tts=True)
                note_event_speak_authorized(ident, "browser", path=path)
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=100.0):
                again = claim_event(ident, "logic", "browser", path=path, dynamic_tts=True)
                self.assertFalse(again.get("granted"))
                self.assertEqual(event_claim_block_reason(ident, "browser", path=path), "served")

    def test_stop_confirmation_feed_row_playable_for_fe(self) -> None:
        from telemetry.live_message_feed import read_live_messages

        ident = stop_confirmation_event_id(session_uid=7, lap=10, compound=19)
        with tempfile.TemporaryDirectory() as folder:
            feed = Path(folder) / "live_messages.json"
            with mock.patch("telemetry.live_message_feed.live_messages_path", return_value=feed):
                with mock.patch(
                    "telemetry.live_race_engineer.orchestrate",
                    return_value={"text": "Stop confirmed.", "planner": "rules", "clips": []},
                ):
                    publish_radio(
                        {
                            "lap": 10,
                            "live_lap": 11,
                            "speak": True,
                            "radio_line": "Stop confirmed. Mediums, lap 11.",
                            "importance": 85,
                            "radio_code": "strategy:new_plan",
                            "session_uid": 7,
                            "event_id": ident,
                            "context": {"stint_compound": 19, "stop_lap": 10},
                        },
                        kind="strategy",
                        commit_brief=False,
                    )
            row = read_live_messages(feed)["messages"][-1]
            self.assertTrue(row.get("speak"))
            self.assertTrue(row.get("dynamic") or row.get("clips"), row)


class Phase5FallbackTextTests(unittest.TestCase):
    def test_decimal_in_mode_score_not_split(self) -> None:
        raw = "Stay out. highest score among applicable modes (4.028)."
        scrubbed = scrub_engineer_internals(raw)
        self.assertNotIn("028)", scrubbed)
        self.assertIn("Stay out", scrubbed)

    def test_first_sentence_keeps_decimal_score(self) -> None:
        text = "Stay out. Reason code 4.028 on file."
        first = first_complete_sentence(text)
        self.assertEqual(first, "Stay out.")


class DriverAnswerDedupTests(unittest.TestCase):
    def test_same_answer_text_two_turns_both_claim(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            a = make_driver_turn_logical_key("evt_turn_a")
            b = make_driver_turn_logical_key("evt_turn_b")
            self.assertTrue(claim_event("evt_a", a, "browser", path=path)["granted"])
            finish_event("evt_a", "played", owner="browser", path=path)
            second = claim_event("evt_b", b, "browser", path=path)
            self.assertTrue(second.get("granted"), second.get("reason"))

    def test_talkback_feed_uses_turn_logical_key(self) -> None:
        from telemetry.live_message_feed import publish_live_message, read_live_messages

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
            self.assertEqual(row["logical_key"], turn_key)


class FeStyleRadioFlowTests(unittest.TestCase):
    """Tokenless browser owner, matching build-1 race-radio.js."""

    def test_recorded_claim_survives_legacy_render_without_render_served(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            ident = "evt_legacy_render"
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=1.0):
                self.assertTrue(claim_event(ident, "logic", "browser", path=path, dynamic_tts=False)["granted"])
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=40.0):
                talkback = claim_event(ident, "logic", "talkback", path=path)
                self.assertFalse(talkback.get("granted"))

    def test_recorded_line_flow_owner_browser(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            ident = "evt_rec"
            ticket = claim_event(ident, "logic", "browser", path=path)
            self.assertTrue(ticket["granted"])
            self.assertIsNone(event_claim_block_reason(ident, "browser", path=path))
            note_event_render_authorized(ident, "browser", path=path)
            self.assertTrue(event_claim_owned(ident, "browser", path=path))
            self.assertTrue(finish_event(ident, "playing", owner="browser", path=path).get("ok"))

    def test_dynamic_line_speak_then_playback(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            ident = "evt_dyn"
            claim_event(ident, "logic", "browser", path=path, dynamic_tts=True)
            self.assertIsNone(event_claim_block_reason(ident, "browser", path=path))
            note_event_speak_authorized(ident, "browser", path=path)
            self.assertEqual(event_claim_block_reason(ident, "browser", path=path), "served")
            self.assertTrue(finish_event(ident, "played", owner="browser", path=path).get("ok"))


if __name__ == "__main__":
    unittest.main()