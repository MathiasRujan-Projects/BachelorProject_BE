"""Phase 5 damage authority: in-lap deferral, ack, get_race_facts call."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_RADIO_PLANNER", "rules")

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.engineer_v2.context import RaceContextBuilder, load_mock_session
from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.p6_tick import detect_forecast_tyre_cliff
from telemetry.engineer_v2.model_facts import ModelFacts, Fact
from telemetry.live_race_engineer import InLapPulser
from telemetry.phase5_damage import (
    maybe_set_damage_ack_from_driver_text,
    reset_damage_session_store,
    set_damage_ack,
)
from telemetry.race_brief import plan_radio  # noqa: E402
from telemetry.strategy_sim import assumed_damage_cost, brief_strategy, damage_for, simulate
from telemetry.strategy_model import fit_prior
from tests.test_phase5_build21 import _monza_27_scenario
from tests.test_strategy_model import _race


class DamageInLapTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_damage_session_store()

    def test_wing_51_defers_box_to_phase5_stay(self) -> None:
        tel = {
            "session_uid": 90,
            "player_car_index": 21,
            "lap": {"current_lap_num": 1, "current_ms": 22100, "car_position": 4},
            "session": {"track_name": "Monza", "total_laps": 27},
            "race_state": {"lap_number": 1},
            "car_damage": {"front_wing_damage": 51},
        }
        brief = {
            "action": "STAY_OUT",
            "strategy": {"call": "STAY_OUT", "call_reason": "optional"},
            "updated_utc": "fresh",
        }
        with mock.patch("telemetry.live_race_engineer.read_brief", return_value=brief):
            pulser = InLapPulser(interval_s=20.0, fetch=lambda: tel, clock=lambda: 0.0)
            pulser.last_decision = {"action": "BOX"}
            first = pulser.maybe_emit(emit=False)
        assert first is not None
        self.assertEqual(first.decision.get("action"), "STAY_OUT")

    def test_damage_ack_suppresses_repeat_air(self) -> None:
        tel = {
            "session_uid": 91,
            "player_car_index": 21,
            "lap": {"current_lap_num": 1},
            "session": {"track_name": "Monza", "total_laps": 27},
            "race_state": {"lap_number": 1},
            "car_damage": {"front_wing_damage": 55},
        }
        brief = {"strategy": {"call": "STAY_OUT"}, "updated_utc": "fresh"}
        set_damage_ack(91, 21, ack=True)
        with mock.patch("telemetry.live_race_engineer.read_brief", return_value=brief):
            with mock.patch("telemetry.live_race_engineer.publish_radio") as pub:
                pulser = InLapPulser(interval_s=20.0, fetch=lambda: tel, clock=lambda: 0.0)
                pulser.maybe_emit(emit=True)
                pub.assert_not_called()

    def test_driver_phrase_sets_ack(self) -> None:
        snap = {"session_uid": 5, "player_car_index": 21, "car_damage": {"front_wing_damage": 40}}
        self.assertTrue(maybe_set_damage_ack_from_driver_text("car feels fine, I continue", snap))

    def test_tyres_feel_fine_does_not_ack(self) -> None:
        snap = {"session_uid": 6, "player_car_index": 21, "car_damage": {"front_wing_damage": 40}}
        self.assertFalse(maybe_set_damage_ack_from_driver_text("tyres feel fine", snap))

    def test_stay_out_wing_51_spoken_information_line(self) -> None:
        brief = plan_radio(
            {},
            lap=0,
            live_lap=1,
            action="STAY_OUT",
            repair_reasons=["Front wing 51%"],
            strategy={
                "call": "STAY_OUT",
                "available": True,
                "cost_basis": {"damage_unrepaired_ms": 3100},
            },
        )
        self.assertTrue(brief["speak"])
        self.assertIn("Front wing 51%", brief["radio_line"])
        self.assertNotIn("Box this lap", brief["radio_line"])


class RaceFactsPhase5Call(unittest.TestCase):
    def test_action_matches_strategy_call(self) -> None:
        frame = load_mock_session()["frames"][-1]
        brief = dict(frame["brief"])
        brief["action"] = "BOX"
        brief["strategy"] = dict(brief.get("strategy") or {})
        brief["strategy"]["call"] = "STAY_OUT"
        facts = RaceContextBuilder().build(frame["telemetry"], brief, None)
        self.assertTrue(facts.decision_fresh)
        self.assertEqual(facts.action, "STAY_OUT")


class MonzaWearAndPlanTests(unittest.TestCase):
    def test_c3_age_10_worst_corner_matches_fixture_slice(self) -> None:
        race = _monza_27_scenario()
        lap16 = race[15]
        self.assertEqual(lap16.tyre_age_at_start, 10)
        self.assertAlmostEqual(lap16.wear_worst_end or 0.0, 48.0, places=1)

    def test_wing_damage_sim_stay_when_repair_not_worth_it(self) -> None:
        race = _monza_27_scenario()
        prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))
        damage = damage_for(assumed_damage_cost(), 51.0)
        sim = simulate(
            race[0],
            race,
            prior,
            total_laps=27,
            session_type=15,
            track_id=11,
            weather=0,
            damage=damage,
        )
        brief = brief_strategy(sim)
        self.assertEqual(brief.get("call"), "STAY_OUT")


class P6CliffShadowBand(unittest.TestCase):
    def test_cliff_shadow_logs_outside_on_air_band(self) -> None:
        from telemetry.engineer_v2.p6_tick import FORECAST_TYRE_CLIFF_SHADOW_MAX_LAPS

        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        model = ModelFacts(tyre_laps_to_cliff=Fact(5, "phase5_forecast", True, "laps"))
        cand, reason = detect_forecast_tyre_cliff(facts, model)
        self.assertIsNone(reason)
        assert cand is not None
        self.assertEqual(cand.disposition, "shadow")
        self.assertIn("cliff_band=shadow_trace", cand.evidence)
        at_limit = ModelFacts(
            tyre_laps_to_cliff=Fact(FORECAST_TYRE_CLIFF_SHADOW_MAX_LAPS, "phase5_forecast", True, "laps"),
        )
        cand8, _ = detect_forecast_tyre_cliff(facts, at_limit)
        assert cand8 is not None
        self.assertEqual(cand8.disposition, "shadow")


if __name__ == "__main__":
    unittest.main()