"""ModelFacts from brief, profile, and RaceFacts. No network or database."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"

from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs, load_mock_session
from telemetry.engineer_v2.model_facts import (
    SOURCE_DRIVER_DNA,
    SOURCE_ENGINEER_PREFS,
    SOURCE_PHASE4_RIDGE,
    SOURCE_PHASE5_FORECAST,
    SOURCE_PHASE5_STRATEGY,
    SOURCE_PHASE8_SHADOW,
    ComposedRaceFacts,
    build_model_facts,
    merge_beside_race_facts,
)

BACKEND = Path(__file__).resolve().parents[1]
SYNTHETIC_BRIEF = {
    "synthetic": True,
    "label": "SYNTHETIC test brief. Not a live Phase 5 export.",
    "updated_utc": "fresh",
    "session_uid": "-7110261100000000001",
    "lap": 18,
    "live_lap": 19,
    "forecast": {
        "available": True,
        "tyre_laps_to_cliff": 11,
        "fuel_margin_laps": 2.4,
        "fuel_laps_left": 30.1,
        "wear_rate_pct": 1.85,
        "slope_ms_per_lap": 42.0,
    },
    "predictions": {
        "model_name": "ridge",
        "next_lap_time_ms": 79120,
        "next_wear_delta": 1.7,
        "next_fuel_kg": 1.18,
    },
    "strategy": {"available": True, "recommendation": "undercut_opportunity"},
}


def _frames():
    return load_mock_session()["frames"]


class ModelFactsTests(unittest.TestCase):
    def test_forecast_and_predictions_when_fresh(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[2])
        brief = {**brief, **{k: v for k, v in SYNTHETIC_BRIEF.items() if k != "synthetic"}}
        race = RaceContextBuilder().build(telemetry, brief, shadow)
        self.assertTrue(race.decision_fresh)
        model = build_model_facts(brief=brief, telemetry=telemetry, race_facts=race, shadow=shadow)
        self.assertEqual(model.tyre_laps_to_cliff.value, 11)
        self.assertEqual(model.tyre_laps_to_cliff.source, SOURCE_PHASE5_FORECAST)
        self.assertTrue(model.tyre_laps_to_cliff.fresh)
        self.assertEqual(model.next_lap_time_ms.value, 79120)
        self.assertEqual(model.next_lap_time_ms.source, SOURCE_PHASE4_RIDGE)
        self.assertEqual(model.driver_archetype.value, "Smooth Driver")
        self.assertEqual(model.driver_archetype.source, SOURCE_DRIVER_DNA)
        self.assertEqual(model.driver_radio_style.value, "balanced")
        self.assertEqual(model.driver_radio_style.source, SOURCE_ENGINEER_PREFS)
        self.assertIsNotNone(model.car_ahead_pace_delta_ms)
        self.assertEqual(model.car_ahead_pace_delta_ms.source, "calc:last_lap_delta")
        self.assertEqual(model.undercut_overcut_threat.value, "undercut_opportunity")
        self.assertEqual(model.undercut_overcut_threat.source, SOURCE_PHASE5_STRATEGY)
        self.assertNotIn("tyre_laps_to_cliff", model.unknown)

    def test_missing_forecast_stays_unknown(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[2])
        brief = dict(brief)
        brief["forecast"] = {"available": False}
        race = RaceContextBuilder().build(telemetry, brief, shadow)
        model = build_model_facts(brief=brief, telemetry=telemetry, race_facts=race)
        self.assertIsNone(model.tyre_laps_to_cliff)
        self.assertIsNone(model.fuel_margin_laps)
        self.assertIn("tyre_laps_to_cliff", model.unknown)
        self.assertIn("fuel_margin_laps", model.unknown)

    def test_stale_brief_hides_ml_predictions(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[2])
        brief = {**brief, **SYNTHETIC_BRIEF}
        brief["updated_utc"] = "stale"
        race = RaceContextBuilder().build(telemetry, brief, shadow)
        self.assertFalse(race.decision_fresh)
        model = build_model_facts(brief=brief, telemetry=telemetry, race_facts=race)
        self.assertIsNone(model.next_lap_time_ms)
        self.assertIsNone(model.tyre_laps_to_cliff)
        self.assertIn("next_lap_time_ms", model.unknown)
        self.assertIn("tyre_laps_to_cliff", model.unknown)

    def test_profile_missing_archetype_unknown(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[2])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = build_model_facts(
                brief=brief,
                telemetry=telemetry,
                backend=root,
            )
            self.assertIsNone(model.driver_archetype)
            self.assertIn("driver_archetype", model.unknown)

    def test_opponent_absent_pace_unknown(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[0])
        model = build_model_facts(brief=brief, telemetry=telemetry)
        self.assertIsNone(model.car_ahead_pace_delta_ms)
        self.assertIsNone(model.car_behind_pace_delta_ms)
        self.assertIn("car_ahead_pace_delta_ms", model.unknown)
        self.assertIn("car_behind_pace_delta_ms", model.unknown)

    def test_safety_car_active_on_composed_race(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[3])
        race = RaceContextBuilder().build(telemetry, brief, shadow)
        model = build_model_facts(brief=brief, telemetry=telemetry, race_facts=race)
        composed = merge_beside_race_facts(race, model)
        self.assertIsInstance(composed, ComposedRaceFacts)
        sc = composed.fact("safety_car")
        self.assertIsNotNone(sc)
        self.assertEqual(sc.value, "sc")
        self.assertNotIn("safety_car", composed.race.unknown)

    def test_shadow_undercut_when_strategy_silent(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[2])
        brief = dict(brief)
        brief["updated_utc"] = "fresh"
        brief["forecast"] = {"available": False}
        shadow = {
            "session_uid": brief.get("session_uid"),
            "completed_lap": brief.get("lap"),
            "strategy": {"recommendation": "overcut_opportunity", "feasible": True},
        }
        race = RaceContextBuilder().build(telemetry, brief, shadow)
        model = build_model_facts(brief=brief, telemetry=telemetry, race_facts=race, shadow=shadow)
        self.assertEqual(model.undercut_overcut_threat.value, "overcut_opportunity")
        self.assertEqual(model.undercut_overcut_threat.source, SOURCE_PHASE8_SHADOW)

    def test_merge_public_shape(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[2])
        race = RaceContextBuilder().build(telemetry, brief, shadow)
        composed = merge_beside_race_facts(race, brief=brief, telemetry=telemetry, shadow=shadow)
        payload = composed.public()
        self.assertIn("race", payload)
        self.assertIn("model", payload)
        self.assertIsInstance(payload["unknown"], list)
        json.dumps(payload)

    def test_no_invented_numbers_when_predictions_empty(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[2])
        brief = dict(brief)
        brief["updated_utc"] = "fresh"
        brief["predictions"] = {}
        race = RaceContextBuilder().build(telemetry, brief, shadow)
        model = build_model_facts(brief=brief, telemetry=telemetry, race_facts=race)
        self.assertIsNone(model.next_lap_time_ms)
        self.assertIn("next_lap_time_ms", model.unknown)


if __name__ == "__main__":
    unittest.main()