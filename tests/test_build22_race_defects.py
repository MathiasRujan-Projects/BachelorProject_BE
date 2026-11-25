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
from telemetry.new_plan_radio_publish import stop_confirmation_event_id  # noqa: E402
from telemetry.pit_window_radio import advance_window_radio  # noqa: E402
from telemetry.race_state import LapSnapshot  # noqa: E402
from telemetry.voice_talkback.audio_bus import claim_event, finish_event  # noqa: E402


def _lap(
    n: int,
    *,
    compound: int,
    age: int,
    wear_delta: float,
    pit: bool = False,
    inlap: bool = False,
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
    )


class InLapPitDetectionTests(unittest.TestCase):
    def test_spa_style_in_lap_stop_on_same_lap_record(self) -> None:
        """L10 still shows C3 at lap start but wear reset and live UDP show C2."""
        prev = _lap(9, compound=18, age=8, wear_delta=3.0)
        cur = _lap(10, compound=18, age=9, wear_delta=-49.4, inlap=True)
        telemetry = {
            "tyre_data": {"tyre_compound_actual": 19, "tyre_age_laps": 1},
            "race_state": {"pit_status": 0, "num_pit_stops": 1},
        }
        fixed = lap_tyres_effective(cur, prev, telemetry=telemetry)
        self.assertTrue(fixed.pit_this_lap)
        self.assertEqual(fixed.compound_at_start, 19)
        self.assertEqual(fixed.tyre_age_at_start, 1)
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

    def test_stale_claim_can_retry(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            ident = "evt_stop_confirm"
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=100.0):
                self.assertTrue(claim_event(ident, "logic-a", "browser", path=path)["granted"])
            with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=115.0):
                retry = claim_event(ident, "logic-a", "talkback", path=path)
            self.assertTrue(retry.get("granted"), retry.get("reason"))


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
            finish_event("evt_a", "played", path=path)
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


if __name__ == "__main__":
    unittest.main()