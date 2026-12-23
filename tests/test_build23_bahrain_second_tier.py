"""Build 2.3 Bahrain second-tier regressions (latency, radio, pit intent, DB)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["F1_PG_ENABLED"] = "0"
os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_ENGINEER_V2_TRACE"] = "0"

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.engineer_v2.turn import HoldingAck  # noqa: E402
from telemetry.lap_stint_reconcile import lap_tyres_effective, reconcile_snapshots  # noqa: E402
from telemetry.live_message_feed import (  # noqa: E402
    feed_poll_interval_ms,
    read_live_messages,
    update_playback,
)
from telemetry.pit_window_radio import advance_window_radio, operational_stop_lap  # noqa: E402
from telemetry.race_brief import plan_radio  # noqa: E402
from telemetry.race_state import LapSnapshot, is_green_lap  # noqa: E402
from telemetry.radio_repeat import adjust_tyres_limit_hits  # noqa: E402
from telemetry.voice_talkback.modes import PttMachine  # noqa: E402
from telemetry.voice_talkback.understand import understand  # noqa: E402


def _strategy(stop: int, *, compound: str = "C1", call: str = "STAY_OUT"):
    tyre = {"C1": "hards", "C2": "mediums", "C3": "softs"}.get(compound, "hards")
    return {
        "available": True,
        "lap": stop - 1,
        "total_laps": 29,
        "call": call,
        "target_lap": stop - 2,
        "stops": [{"lap": stop, "compound": compound, "compound_name": tyre}],
        "pit_window": {"first_lap": stop - 2, "last_lap": stop + 2, "laps": list(range(stop - 2, stop + 3))},
        "recommended_tyre": tyre,
        "recommended_compound": compound,
    }


class LatencyAndFeedTests(unittest.TestCase):
    def test_feed_poll_default_is_250ms(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("F1_RADIO_FEED_POLL_MS", None)
            self.assertEqual(feed_poll_interval_ms(), 250)

    def test_tts_warm_starts_once(self) -> None:
        from telemetry.engineer_v2 import tts_warm

        with mock.patch("telemetry.engineer_v2.voice_orchestrator.render_dynamic", return_value=(b"", {})):
            tts_warm._IN_FLIGHT.clear()
            tts_warm.warm_talkback_tts("Gap ahead is two seconds.")
            tts_warm.warm_talkback_tts("Gap ahead is two seconds.")
            self.assertLessEqual(len(tts_warm._IN_FLIGHT), 1)

    def test_holding_ack_mark_ready_does_not_interrupt_started_ack(self) -> None:
        orch = mock.MagicMock()
        hold = HoldingAck(orch, lambda: None)
        hold._answer_id = "ans1"
        hold._started = True
        hold.mark_ready("ans1")
        orch.suppress_holding_ack_for_answer.assert_not_called()


class PitWindowRadioTests(unittest.TestCase):
    def test_operational_stop_lap_not_optimizer_target(self) -> None:
        strat = _strategy(10, compound="C3")
        strat["target_lap"] = 5
        self.assertEqual(operational_stop_lap(strat), 10)

    def test_no_phantom_staying_out_while_stop_still_ahead(self) -> None:
        state = {"announced": "target", "target": 7, "first": 5, "last": 11}
        event, _ = advance_window_radio(
            state,
            strategy=_strategy(10),
            live_lap=7,
            pitted=False,
        )
        if event is not None:
            self.assertNotEqual(event.get("phase"), "staying_out")

    def test_tyres_limit_suppressed_on_no_stop_plan(self) -> None:
        strat = {"available": True, "lap": 26, "total_laps": 29, "stops": [], "call": "STAY_OUT"}
        hits = [{"code": "tyres_limit", "line": "Tyres are past the cut.", "score": 5}]
        out = adjust_tyres_limit_hits(hits, strategy=strat, live_lap=26, total_laps=29, pitted=False)
        self.assertEqual(out, [])


class PitIntentTests(unittest.TestCase):
    def test_lap_nine_word(self) -> None:
        u = understand("I want to pit on lap nine")
        self.assertEqual(u.lap, 9)


class TargetLapTimeTests(unittest.TestCase):
    def test_pit_laps_excluded_from_recent_pace(self) -> None:
        from telemetry.engineer_v2.tools_race import _recent_lap_times_ms

        telem = {
            "session_history_by_car": {
                0: {
                    "laps": [
                        {"lap_time_ms": 113_400, "pit": True},
                        {"lap_time_ms": 94_500},
                        {"lap_time_ms": 94_800},
                    ]
                }
            }
        }
        pace = _recent_lap_times_ms(telem, 0, fallback=113_400)
        self.assertIsNotNone(pace)
        self.assertLess(pace, 100_000)


class GreenLapTests(unittest.TestCase):
    def test_lap_after_pit_exit_can_be_green(self) -> None:
        lap = LapSnapshot(
            session_uid=1,
            vehicle_idx=21,
            lap_number=13,
            lap_time_ms=94_500,
            is_inlap=True,
            is_outlap=False,
            pit_this_lap=False,
        )
        tel = {"race_state": {"pit_status": 0, "driver_status": 4}}
        fixed = lap_tyres_effective(lap, None, telemetry=tel)
        self.assertTrue(is_green_lap(fixed))


class AckDropLogTests(unittest.TestCase):
    def test_skipped_ack_logged_as_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "feed.json"
            from telemetry.live_message_feed import publish_live_message

            publish_live_message(
                lap_number=5,
                text="Copy.",
                kind="talkback_ack",
                event_id="evt_ack_drop",
                path=path,
                context={"holding_ack_clip_id": "PHASE9_ACK_001"},
            )
            with mock.patch("telemetry.radio_delivery.log_delivery") as logged:
                self.assertTrue(update_playback("evt_ack_drop", "skipped", path=path))
                states = [call.args[0] for call in logged.call_args_list]
                self.assertIn("dropped", states)


class UserDbSamplingTests(unittest.TestCase):
    def test_extra_json_slim_by_default(self) -> None:
        from telemetry.userdb.rows import player_udp_row

        with mock.patch.dict(os.environ, {"F1_USERDB_EXTRA_JSON": "0"}, clear=False):
            row = player_udp_row(
                {
                    "race_state": {"lap": 1, "vehicle_idx": 21},
                    "driver_inputs": {},
                    "lap": {"current_lap_num": 1},
                    "frame_id": 9,
                    "session_time": 1.0,
                    "session_uid": 1,
                    "car_idx": 21,
                },
                user_id="u",
                session_id="s",
                player_idx=21,
            )
            assert row is not None
            self.assertIn("packet_types", row["extra_json"])
            self.assertNotIn("cars_progress", row["extra_json"])


class PttToggleTests(unittest.TestCase):
    def test_toggle_timeout_floor_is_15s(self) -> None:
        machine = PttMachine("toggle", timeout_s=10.0)
        self.assertGreaterEqual(machine.timeout_s, 15.0)


if __name__ == "__main__":
    unittest.main()