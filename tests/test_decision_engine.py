"""PHASE 4 Decision Engine: scoring, applicability, confidence, no future."""
from __future__ import annotations

import inspect
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.decision_engine import (  # noqa: E402
    EngineConfig,
    GapContext,
    Predictions,
    always_stay_out,
    applicable_actions,
    decide,
    pred_quality_from_mae,
)
from telemetry.ml_models import FEATURE_COLUMNS, extract_features  # noqa: E402
from telemetry.race_state import LapSnapshot, build_race_state  # noqa: E402


def _s(n: int, **kwargs) -> LapSnapshot:
    base = dict(
        session_uid=1,
        vehicle_idx=21,
        lap_number=n,
        track="Alpha",
        lap_time_ms=80_000,
        is_outlap=False,
        is_inlap=False,
        compound_at_start=17,
        tyre_age_at_start=n - 1,
        fuel_at_start_kg=60.0,
        fuel_at_end_kg=58.8,
        fuel_consumed_kg=1.2,
        delta_previous_lap_ms=0,
        rolling_mean_3_lap_ms=80_000.0,
        rolling_median_3_lap_ms=80_000.0,
        rolling_mean_5_lap_ms=80_000.0,
        pace_delta_from_stint_baseline_ms=0.0,
        stint_id=1,
        lap_in_stint=n,
        wear_avg_start=10.0,
        wear_avg_end=11.2,
        wear_delta_avg=1.2,
        pit_this_lap=False,
        had_safety_car=False,
        start_position=4,
        end_position=4,
        positions_gained=0,
        weather=0,
        track_temperature=30,
        air_temperature=22,
    )
    base.update(kwargs)
    return LapSnapshot(**base)  # type: ignore[arg-type]


def _pred(**kwargs) -> Predictions:
    base = dict(
        next_lap_time_ms=80_100.0,
        next_wear_delta=1.3,
        next_fuel_kg=1.21,
        naive_next_lap_time_ms=80_000.0,
        naive_next_wear_delta=1.2,
        naive_next_fuel_kg=1.2,
        train_mae={"next_lap_time_ms": 400.0, "next_wear_delta": 0.2, "next_fuel_kg": 0.05},
    )
    base.update(kwargs)
    return Predictions(**base)  # type: ignore[arg-type]


def _decide(current: LapSnapshot, pred: Predictions, gaps=None) -> dict:
    hist = [current]
    state = build_race_state(current, hist)
    feats = extract_features(current, hist)
    return decide(state=state, current=current, features=feats, predictions=pred, gaps=gaps)


class ApplicabilityTests(unittest.TestCase):
    def test_pit_lap_only_not_available(self) -> None:
        cur = _s(10, pit_this_lap=True, is_inlap=True, lap_time_ms=95_000)
        acts = applicable_actions(cur, _pred(), GapContext())
        self.assertEqual(acts, ["NOT_AVAILABLE"])
        d = _decide(cur, _pred())
        self.assertEqual(d["action"], "NOT_AVAILABLE")
        self.assertIsNotNone(d["not_available_reason"])

    def test_attack_not_applicable_when_leading(self) -> None:
        cur = _s(12, end_position=1, tyre_age_at_start=8, lap_in_stint=12)
        acts = applicable_actions(cur, _pred(), GapContext())
        self.assertNotIn("ATTACK", acts)
        self.assertIn("DEFEND", acts)

    def test_box_not_applicable_early_stint(self) -> None:
        cur = _s(2, tyre_age_at_start=1, lap_in_stint=2)
        acts = applicable_actions(cur, _pred(), GapContext())
        self.assertNotIn("BOX", acts)


class ScoringTests(unittest.TestCase):
    def test_box_components_present_and_can_win(self) -> None:
        cur = _s(20, tyre_age_at_start=22, lap_in_stint=20, end_position=5)
        pred = _pred(next_wear_delta=3.6)
        d = _decide(cur, pred)
        self.assertIn("BOX", d["scores"])
        comps = d["scores"]["BOX"]
        for key in ("tyre_benefit_age", "tyre_benefit_wear", "pit_loss", "position_risk", "expected_gain", "total"):
            self.assertIn(key, comps)
        self.assertLess(comps["pit_loss"], 0)
        self.assertEqual(d["action"], "BOX")

    def test_fresh_tyres_stay_out(self) -> None:
        cur = _s(8, tyre_age_at_start=6, lap_in_stint=8, end_position=3)
        d = _decide(cur, _pred(next_wear_delta=1.2, next_lap_time_ms=80_000.0))
        self.assertEqual(d["action"], "STAY_OUT")
        self.assertIn("STAY_OUT", d["scores"])

    def test_always_stay_out_baseline_ignores_ml(self) -> None:
        self.assertEqual(always_stay_out(_s(8)), "STAY_OUT")
        self.assertEqual(always_stay_out(_s(8, pit_this_lap=True, is_inlap=True)), "NOT_AVAILABLE")


class ConfidenceTests(unittest.TestCase):
    def test_high_mae_lowers_quality(self) -> None:
        good = pred_quality_from_mae(200.0, 1000.0)
        bad = pred_quality_from_mae(20_000.0, 1000.0)
        self.assertGreater(good, bad)

    def test_confidence_drops_with_mae(self) -> None:
        cur = _s(10, tyre_age_at_start=8, lap_in_stint=10)
        low = _decide(cur, _pred(train_mae={"next_lap_time_ms": 200.0, "next_wear_delta": 0.1, "next_fuel_kg": 0.02}))
        high = _decide(cur, _pred(train_mae={"next_lap_time_ms": 25_000.0, "next_wear_delta": 4.0, "next_fuel_kg": 2.0}))
        self.assertGreater(low["confidence"], high["confidence"])
        self.assertFalse(low["confidence_is_probability"])
        for key in (
            "race_state_completeness",
            "input_feature_fraction",
            "prediction_mae_quality",
            "action_score_margin",
        ):
            self.assertIn(key, low["confidence_parts"])


class SeparationTests(unittest.TestCase):
    def test_decide_signature_has_no_next_lap(self) -> None:
        params = inspect.signature(decide).parameters
        for name in params:
            self.assertNotIn("next", name.lower())
            self.assertNotIn("future", name.lower())
            self.assertNotIn("eval", name.lower())

    def test_payload_has_no_evaluation(self) -> None:
        d = _decide(_s(10), _pred())
        self.assertNotIn("evaluation", d)
        self.assertNotIn("historical_strategy", d)
        json_keys = set(d.keys())
        self.assertTrue({"action", "confidence", "scores", "alternatives", "predictions"} <= json_keys)

    def test_missing_features_still_json_numbers(self) -> None:
        cur = _s(5, rolling_mean_3_lap_ms=None, rolling_mean_5_lap_ms=None)
        d = _decide(cur, _pred())
        self.assertIn(d["action"], {"STAY_OUT", "NO_ACTION", "PUSH", "MANAGE_TYRES", "MANAGE_FUEL", "ATTACK", "DEFEND", "BOX"})
        self.assertEqual(len(extract_features(cur, [cur])), len(FEATURE_COLUMNS))


class ConfigTests(unittest.TestCase):
    def test_weights_are_not_empty(self) -> None:
        cfg = EngineConfig()
        self.assertIn("box_pit_loss", cfg.weights)
        self.assertGreater(cfg.pit_loss_ms, 0)


if __name__ == "__main__":
    unittest.main()
