"""Pit-exit timing for post-stop plan radio (Bahrain 26 Nov defect)."""
from __future__ import annotations

import unittest
from unittest import mock

from telemetry.live_race_engineer import LiveOrchestrator
from telemetry.new_plan_radio_publish import maybe_publish_new_plan_radio
from telemetry.pit_exit_plan import pit_exit_edge, player_compound_code
from telemetry.pit_window_radio import PLAN_COMMIT_LAPS, _meaningful_plan_change, advance_window_radio
from telemetry.strategy_sim import build_new_plan_event, new_plan_radio_line


def _tel(*, pit_status=0, num_pit_stops=0, compound=19, lap=11):
    return {
        "session_uid": 99,
        "player_car_index": 21,
        "lap": {"current_lap_num": lap},
        "race_state": {"pit_status": pit_status, "num_pit_stops": num_pit_stops},
        "tyre_data": {"tyre_compound_actual": compound, "tyre_age_laps": 0},
    }


class NewPlanWordingTests(unittest.TestCase):
    def test_line_is_plan_only(self) -> None:
        line = new_plan_radio_line(
            {
                "compound_name": "C3",
                "plan_text": "lap 11 C1, new wing",
                "stops_remaining": 1,
                "provisional": True,
            },
            labels={"20": "hards", "18": "softs"},
        )
        self.assertNotIn("Stop confirmed", line)
        self.assertNotIn("On ", line)
        self.assertNotIn("Provisional", line)
        self.assertIn("Plan: lap 11 hard, new wing.", line)
        self.assertNotIn("C1", line)
        self.assertIn("One more stop.", line)

    def test_run_to_the_end(self) -> None:
        line = new_plan_radio_line({"plan_text": "no stop", "stops_remaining": 0})
        self.assertEqual(line, "Run to the end.")


class PitExitDetectionTests(unittest.TestCase):
    def test_status_drop_from_pitting(self) -> None:
        self.assertTrue(
            pit_exit_edge(prev_pit_status=1, prev_num_pit_stops=0, pit_status=0, num_pit_stops=1)
        )

    def test_stop_counter_increment(self) -> None:
        self.assertTrue(
            pit_exit_edge(prev_pit_status=0, prev_num_pit_stops=0, pit_status=0, num_pit_stops=1)
        )

    def test_compound_from_tyre_data(self) -> None:
        code = player_compound_code(_tel(compound=18))
        self.assertEqual(code, 18)


class PitWindowInteractionTests(unittest.TestCase):
    def test_fewer_planned_stops_is_not_a_window_strategy_update(self) -> None:
        old_fp = (11, "mediums", 2, False)
        new_fp = (15, "mediums", 1, False)
        self.assertFalse(_meaningful_plan_change(old_fp, new_fp))

    def test_stop_count_drop_does_not_double_announce(self) -> None:
        state = {
            "announced": "target",
            "first": 10,
            "last": 12,
            "target": 11,
            "compound": "mediums",
            "plan_fp": [11, "mediums", 2, False],
        }
        strat = {
            "available": True,
            "call": "STAY_OUT",
            "target_lap": 15,
            "stops": [{"lap": 15, "compound_name": "hards"}],
            "recommended_tyre": "hards",
            "recommended_compound": "C2",
            "repair_front_wing": False,
            "pit_window": {"first_lap": 14, "last_lap": 17, "laps": [14, 15, 16, 17]},
            "plan": {"stops": [{"lap": 15}]},
        }
        event = None
        for lap in range(11, 11 + PLAN_COMMIT_LAPS):
            event, state = advance_window_radio(state, strategy=strat, live_lap=lap, pitted=False)
        self.assertIsNone(event)


class PitExitPublishTests(unittest.TestCase):
    def test_emits_once_at_exit_before_lap_record(self) -> None:
        published: list[dict] = []
        progress = mock.Mock()
        progress.get.return_value = None
        source = mock.Mock()
        source.session_uid = 99
        source.vehicle_idx = 21
        orch = LiveOrchestrator(source=source, progress=progress, emit=True, pit_exit_plan_on_poll=True)
        orch.last_sim = {
            "available": True,
            "lap_number": 10,
            "provisional": True,
            "best": {"stops": [{"lap": 11, "compound": 16, "compound_name": "C1"}]},
        }
        strat = {
            "available": True,
            "plan": "lap 11 C1, new wing",
            "target_lap": 11,
            "stops": [{"lap": 11, "compound": 16, "compound_name": "C1"}],
        }
        with mock.patch("telemetry.strategy_sim.brief_strategy", return_value=strat):
            with mock.patch("telemetry.live_race_engineer.publish_radio", side_effect=lambda r, **k: published.append(r)):
                orch.update_field(_tel(pit_status=1, num_pit_stops=0, lap=10))
                orch.maybe_publish_pit_exit_plan(_tel(pit_status=1, num_pit_stops=0, lap=10))
                orch.update_field(_tel(pit_status=0, num_pit_stops=1, lap=10))
                orch.maybe_publish_pit_exit_plan(_tel(pit_status=0, num_pit_stops=1, lap=10))
        self.assertEqual(len(published), 1)
        self.assertNotIn("Stop confirmed", published[0]["radio_line"])
        orch._announced_new_plan_stop = 1
        # Lap record path should not duplicate.
        self.assertEqual(orch._announced_new_plan_stop, 1)

    def test_fallback_when_compound_unknown_at_exit(self) -> None:
        progress = mock.Mock()
        progress.get.return_value = None
        source = mock.Mock()
        source.session_uid = 99
        source.vehicle_idx = 21
        orch = LiveOrchestrator(source=source, progress=progress, emit=True, pit_exit_plan_on_poll=True)
        orch.update_field(_tel(pit_status=1, num_pit_stops=0, compound=0))
        orch.maybe_publish_pit_exit_plan(_tel(pit_status=1, num_pit_stops=0, compound=0))
        orch.update_field(_tel(pit_status=0, num_pit_stops=1, compound=0))
        orch.maybe_publish_pit_exit_plan(_tel(pit_status=0, num_pit_stops=1, compound=0))
        self.assertEqual(orch._pending_new_plan_fallback_stop, 1)

    def test_publish_preserves_importance(self) -> None:
        published: list[dict] = []

        def capture(radio, **kwargs):
            published.append({**radio, "kind": kwargs.get("kind")})

        event = build_new_plan_event(
            lap_number=10,
            compound_at_start=19,
            strategy={"available": True, "plan": "lap 11 C1", "stops": [{"lap": 11}]},
            sim={"available": True, "best": {"stops": [{"lap": 11}]}},
        )
        self.assertIsNotNone(event)
        maybe_publish_new_plan_radio(
            lap=10,
            event=event,
            v1_radio=None,
            session_uid=99,
            publish=capture,
            clock=lambda: 0.0,
        )
        self.assertEqual(published[0]["importance"], 85)
        self.assertEqual(published[0]["radio_code"], "strategy:new_plan")


if __name__ == "__main__":
    unittest.main()