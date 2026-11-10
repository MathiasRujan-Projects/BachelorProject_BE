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
    BOX_FALLBACK_DEGRADED,
    BOX_FALLBACK_RIDGE,
    ENGINE_VERSION,
    MODE_RULES_LEGACY,
    MODE_RULES_V3,
    MODE_SOURCE_NAIVE,
    MODE_SOURCE_RIDGE,
    EngineConfig,
    GapContext,
    Predictions,
    always_stay_out,
    applicable_actions,
    count_valid_wear_obs,
    decide,
    fuel_to_finish,
    pit_entry_before_finish,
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
        naive_rolling_next_fuel_kg=1.2,
        train_mae={"next_lap_time_ms": 400.0, "next_wear_delta": 0.2, "next_fuel_kg": 0.05},
    )
    base.update(kwargs)
    return Predictions(**base)  # type: ignore[arg-type]


def _hist(n: int, **kwargs) -> list[LapSnapshot]:
    return [_s(i, **kwargs) for i in range(1, n + 1)]


def _decide(
    current: LapSnapshot,
    pred: Predictions,
    gaps=None,
    config=None,
    strategy=None,
    forecast=None,
    total_laps=None,
    history=None,
) -> dict:
    hist = history if history is not None else [current]
    state = build_race_state(current, hist)
    feats = extract_features(current, hist)
    return decide(
        state=state,
        current=current,
        features=feats,
        predictions=pred,
        gaps=gaps,
        config=config,
        strategy=strategy,
        forecast=forecast,
        total_laps=total_laps,
        history=hist,
    )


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
    def test_ridge_heuristic_box_components_present_and_can_win(self) -> None:
        cur = _s(20, tyre_age_at_start=22, lap_in_stint=20, end_position=5)
        pred = _pred(next_wear_delta=3.6)
        d = _decide(cur, pred, config=EngineConfig(box_fallback=BOX_FALLBACK_RIDGE))
        self.assertIn("BOX", d["scores"])
        comps = d["scores"]["BOX"]
        for key in ("tyre_benefit_age", "tyre_benefit_wear", "pit_loss", "position_risk", "expected_gain", "total"):
            self.assertIn(key, comps)
        self.assertLess(comps["pit_loss"], 0)
        self.assertEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase4_ridge_heuristic")

    def test_fresh_tyres_stay_out(self) -> None:
        cur = _s(8, tyre_age_at_start=6, lap_in_stint=8, end_position=3)
        d = _decide(cur, _pred(next_wear_delta=1.2, next_lap_time_ms=80_000.0))
        self.assertNotEqual(d["action"], "BOX")
        self.assertIn("STAY_OUT", d["scores"])

    def test_always_stay_out_baseline_ignores_ml(self) -> None:
        self.assertEqual(always_stay_out(_s(8)), "STAY_OUT")
        self.assertEqual(always_stay_out(_s(8, pit_this_lap=True, is_inlap=True)), "NOT_AVAILABLE")


def _eval_ok(**mae: float) -> dict:
    return {
        "eval_mae": {
            "next_lap_time_ms": mae.get("next_lap_time_ms", 400.0),
            "next_wear_delta": mae.get("next_wear_delta", 0.12),
            "next_fuel_kg": mae.get("next_fuel_kg", 0.016),
        },
        "eval_meta": {"status": "ok", "stale": False, "missing": False, "n_folds": 20, "n": 938},
    }


class ConfidenceTests(unittest.TestCase):
    def test_high_mae_lowers_quality(self) -> None:
        good = pred_quality_from_mae(200.0, 1000.0)
        bad = pred_quality_from_mae(20_000.0, 1000.0)
        self.assertGreater(good, bad)
        self.assertEqual(pred_quality_from_mae(None, 1000.0), 0.0)

    def test_confidence_uses_naive_eval_mae_not_ridge_train(self) -> None:
        cur = _s(10, tyre_age_at_start=8, lap_in_stint=10)
        low = _decide(
            cur,
            _pred(
                train_mae={"next_lap_time_ms": 25_000.0, "next_wear_delta": 4.0, "next_fuel_kg": 2.0},
                **_eval_ok(next_lap_time_ms=200.0, next_wear_delta=0.1, next_fuel_kg=0.02),
            ),
        )
        high = _decide(
            cur,
            _pred(
                train_mae={"next_lap_time_ms": 50.0, "next_wear_delta": 0.01, "next_fuel_kg": 0.001},
                **_eval_ok(next_lap_time_ms=25_000.0, next_wear_delta=4.0, next_fuel_kg=2.0),
            ),
        )
        self.assertGreater(low["confidence"], high["confidence"])
        self.assertGreater(
            low["confidence_parts"]["live_predictor_eval_quality"],
            high["confidence_parts"]["live_predictor_eval_quality"],
        )
        self.assertEqual(low["action"], high["action"])
        self.assertFalse(low["confidence_is_probability"])
        self.assertEqual(low["confidence_kind"], "quality_indicator")
        for key in (
            "race_state_completeness",
            "input_feature_fraction",
            "live_predictor_eval_quality",
            "action_score_margin",
        ):
            self.assertIn(key, low["confidence_parts"])

    def test_missing_eval_metrics_are_conservative(self) -> None:
        cur = _s(10, tyre_age_at_start=8, lap_in_stint=10)
        ok = _decide(cur, _pred(**_eval_ok()))
        missing = _decide(
            cur,
            _pred(),
            config=EngineConfig(load_predictor_eval=False),
        )
        self.assertEqual(missing["confidence_parts"]["live_predictor_eval_quality"], 0.0)
        self.assertTrue(missing["predictor_eval"]["missing"])
        self.assertLess(missing["confidence"], ok["confidence"])
        self.assertEqual(ok["action"], missing["action"])
        self.assertFalse(missing["confidence_is_probability"])

    def test_stale_eval_metrics_are_conservative(self) -> None:
        cur = _s(10, tyre_age_at_start=8, lap_in_stint=10)
        stale = _decide(
            cur,
            _pred(),
            config=EngineConfig(
                load_predictor_eval=False,
                predictor_eval_mae={
                    "next_lap_time_ms": 200.0,
                    "next_wear_delta": 0.1,
                    "next_fuel_kg": 0.02,
                },
                predictor_eval_meta={
                    "status": "stale",
                    "stale": True,
                    "missing": False,
                    "n_folds": 7,
                    "n": 326,
                },
            ),
        )
        self.assertEqual(stale["confidence_parts"]["live_predictor_eval_quality"], 0.0)
        self.assertTrue(stale["predictor_eval"]["stale"])
        self.assertEqual(stale["confidence_kind"], "quality_indicator")

    def test_full_corpus_naive_loro_is_usable(self) -> None:
        from telemetry.decision_engine import load_predictor_eval_table

        load_predictor_eval_table.cache_clear()
        mae, meta = load_predictor_eval_table()
        self.assertEqual(meta["status"], "ok")
        self.assertFalse(meta["stale"])
        self.assertFalse(meta["missing"])
        self.assertGreaterEqual(int(meta["n_folds"]), 15)
        self.assertIsNotNone(mae["next_lap_time_ms"])
        self.assertIsNotNone(mae["next_wear_delta"])
        self.assertIsNotNone(mae["next_fuel_kg"])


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
        self.assertEqual(cfg.mode_prediction_source, MODE_SOURCE_NAIVE)
        self.assertEqual(cfg.box_fallback, BOX_FALLBACK_DEGRADED)
        self.assertEqual(cfg.version, ENGINE_VERSION)


class ModeScoringTests(unittest.TestCase):
    def test_push_uses_naive_previous_pace_not_ridge(self) -> None:
        cur = _s(10, tyre_age_at_start=8, lap_in_stint=10, rolling_mean_3_lap_ms=80_000.0)
        pred = _pred(
            next_lap_time_ms=85_000.0,
            naive_next_lap_time_ms=79_000.0,
            next_wear_delta=1.3,
            naive_next_wear_delta=1.2,
        )
        d = _decide(cur, pred)
        self.assertEqual(d["scores"]["PUSH"]["pace_source"], "naive_previous")
        self.assertAlmostEqual(d["scores"]["PUSH"]["expected_pace_benefit_s"], 1.0)
        self.assertEqual(d["action"], "PUSH")
        ridge = _decide(cur, pred, config=EngineConfig(mode_prediction_source=MODE_SOURCE_RIDGE))
        self.assertEqual(ridge["scores"]["PUSH"]["pace_source"], "ridge")
        self.assertLess(ridge["scores"]["PUSH"]["total"], 0)
        self.assertNotEqual(ridge["action"], "PUSH")

    def test_attack_uses_observed_stint_trend_not_ridge(self) -> None:
        cur = _s(
            10,
            tyre_age_at_start=8,
            lap_in_stint=10,
            end_position=4,
            lap_time_ms=79_600,
            pace_delta_from_stint_baseline_ms=-400.0,
            delta_previous_lap_ms=-200.0,
        )
        pred = _pred(
            next_lap_time_ms=70_000.0,
            naive_next_lap_time_ms=79_600.0,
            next_wear_delta=1.0,
            naive_next_wear_delta=1.0,
        )
        gaps = GapContext(avg_delta_to_front_ms=200.0)
        d = _decide(cur, pred, gaps=gaps)
        self.assertEqual(d["scores"]["ATTACK"]["pace_source"], "observed_stint_baseline")
        self.assertAlmostEqual(d["scores"]["ATTACK"]["pace_component"], 0.4)
        self.assertNotEqual(d["scores"]["ATTACK"]["pace_source"], "ridge")
        self.assertGreater(d["scores"]["ATTACK"]["close_component"], 0.5)
        self.assertEqual(d["action"], "ATTACK")

    def test_manage_tyres_uses_naive_previous_wear_not_ridge(self) -> None:
        hist = _hist(10, wear_delta_avg=1.2)
        cur = hist[-1]
        pred = _pred(
            next_wear_delta=0.4,
            naive_next_wear_delta=3.5,
            next_lap_time_ms=80_100.0,
            naive_next_lap_time_ms=80_000.0,
        )
        d = _decide(cur, pred, history=hist)
        self.assertEqual(d["scores"]["MANAGE_TYRES"]["wear_source"], "naive_previous")
        self.assertAlmostEqual(d["scores"]["MANAGE_TYRES"]["predicted_degradation"], 3.5)
        self.assertEqual(d["action"], "MANAGE_TYRES")
        ridge = _decide(cur, pred, config=EngineConfig(mode_prediction_source=MODE_SOURCE_RIDGE), history=hist)
        self.assertEqual(ridge["scores"]["MANAGE_TYRES"]["wear_source"], "ridge")
        self.assertAlmostEqual(ridge["scores"]["MANAGE_TYRES"]["predicted_degradation"], 0.4)
        self.assertNotEqual(ridge["action"], "MANAGE_TYRES")

    def test_ridge_predictions_remain_in_diagnostics(self) -> None:
        cur = _s(10)
        pred = _pred(next_lap_time_ms=81_234.0, next_wear_delta=1.77, next_fuel_kg=1.33)
        d = _decide(cur, pred)
        payload = d["predictions"]
        self.assertEqual(payload["next_lap_time_ms"], 81_234.0)
        self.assertEqual(payload["next_wear_delta"], 1.77)
        self.assertEqual(payload["next_fuel_kg"], 1.33)
        self.assertEqual(payload["naive_next_lap_time_ms"], 80_000.0)
        self.assertEqual(payload["naive_rolling_next_fuel_kg"], 1.2)
        self.assertEqual(payload["mode_prediction_source"], MODE_SOURCE_NAIVE)
        self.assertEqual(payload["scoring_inputs"]["pace_source"], "naive_previous")

    def test_phase5_box_still_wins_when_available(self) -> None:
        cur = _s(20, tyre_age_at_start=22, lap_in_stint=20)
        pred = _pred(
            naive_next_lap_time_ms=70_000.0,
            next_lap_time_ms=70_000.0,
            naive_next_wear_delta=3.5,
            next_wear_delta=3.5,
        )
        strategy = {
            "available": True,
            "box_this_lap": True,
            "box_now_vs_stay_s": -4.0,
        }
        d = _decide(cur, pred, strategy=strategy)
        self.assertEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase5_strategy_sim")
        self.assertAlmostEqual(d["scores"]["BOX"]["total"], 4.0)

    def test_missing_naive_uses_observed_never_ridge(self) -> None:
        cur = _s(
            10,
            tyre_age_at_start=8,
            lap_in_stint=10,
            lap_time_ms=80_000,
            rolling_mean_3_lap_ms=80_000.0,
            wear_delta_avg=1.2,
            fuel_consumed_kg=1.2,
        )
        pred = Predictions(
            next_lap_time_ms=70_000.0,
            next_wear_delta=1.0,
            next_fuel_kg=2.0,
            naive_next_lap_time_ms=None,
            naive_next_wear_delta=None,
            naive_next_fuel_kg=None,
            naive_rolling_next_fuel_kg=None,
            train_mae={"next_lap_time_ms": 400.0, "next_wear_delta": 0.2, "next_fuel_kg": 0.05},
        )
        d = _decide(cur, pred)
        inputs = d["predictions"]["scoring_inputs"]
        self.assertEqual(inputs["pace_source"], "observed_lap_time")
        self.assertEqual(inputs["wear_source"], "observed_wear")
        self.assertIn(inputs["fuel_source"], {"observed_recent_fuel_mean", "observed_fuel"})
        self.assertNotEqual(inputs["pace_source"], "ridge")
        self.assertNotEqual(inputs["wear_source"], "ridge")
        self.assertNotEqual(inputs["fuel_source"], "ridge")
        self.assertNotEqual(d["action"], "PUSH")
        self.assertNotEqual(d["action"], "MANAGE_FUEL")
        self.assertEqual(d["predictions"]["next_lap_time_ms"], 70_000.0)
        self.assertEqual(d["predictions"]["next_wear_delta"], 1.0)
        self.assertEqual(d["predictions"]["next_fuel_kg"], 2.0)
        ridge = _decide(cur, pred, config=EngineConfig(mode_prediction_source=MODE_SOURCE_RIDGE))
        self.assertEqual(ridge["predictions"]["scoring_inputs"]["pace_source"], "ridge")
        self.assertEqual(ridge["action"], "PUSH")

    def test_from_bundle_output_maps_ridge_and_naive_fields(self) -> None:
        pred = Predictions.from_bundle_output(
            {
                "next_lap_time_ms": 81_000.0,
                "next_wear_delta": 1.4,
                "next_fuel_kg": 1.25,
                "next_lap_time_ms__naive_previous": 80_000.0,
                "next_wear_delta__naive_previous": 1.1,
                "next_fuel_kg__naive_previous": 1.2,
                "next_fuel_kg__naive_rolling": 1.22,
                "model_name": "ridge",
                "next_lap_time_ms__train_mae": 400.0,
            }
        )
        self.assertEqual(pred.next_lap_time_ms, 81_000.0)
        self.assertEqual(pred.naive_next_lap_time_ms, 80_000.0)
        self.assertEqual(pred.naive_rolling_next_fuel_kg, 1.22)
        d = _decide(_s(8), pred)
        self.assertEqual(d["predictions"]["next_lap_time_ms"], 81_000.0)
        self.assertEqual(d["predictions"]["naive_rolling_next_fuel_kg"], 1.22)

    def test_offline_ridge_heuristic_still_uses_ridge_wear(self) -> None:
        cur = _s(20, tyre_age_at_start=22, lap_in_stint=20, end_position=5)
        pred = _pred(next_wear_delta=3.6, naive_next_wear_delta=0.5)
        d = _decide(cur, pred, config=EngineConfig(box_fallback=BOX_FALLBACK_RIDGE))
        self.assertEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase4_ridge_heuristic")
        self.assertGreater(d["scores"]["BOX"]["tyre_benefit_wear"], 0)
        live = _decide(cur, pred)
        self.assertNotEqual(live["action"], "BOX")
        self.assertEqual(live["box_source"], "phase4_degraded_no_optional")
        self.assertTrue(live["degraded_mode"]["optional_box_suppressed"])


class DrivingModeTests(unittest.TestCase):
    def test_fuel_surplus_does_not_call_manage_fuel(self) -> None:
        hist = _hist(10, tyre_age_at_start=8)
        d = _decide(hist[-1], _pred(), total_laps=50, history=hist)
        ft = d["predictions"]["scoring_inputs"]["fuel_to_finish"]
        self.assertTrue(ft["available"])
        self.assertGreater(ft["conservative_margin_laps"], 0.5)
        self.assertNotIn("MANAGE_FUEL", d["applicable"])
        self.assertNotEqual(d["action"], "MANAGE_FUEL")

    def test_fuel_deficit_calls_manage_fuel(self) -> None:
        hist = _hist(10, tyre_age_at_start=8)
        d = _decide(hist[-1], _pred(), total_laps=70, history=hist)
        ft = d["predictions"]["scoring_inputs"]["fuel_to_finish"]
        self.assertTrue(ft["available"])
        self.assertLess(ft["conservative_margin_laps"], 0.5)
        self.assertIn("MANAGE_FUEL", d["applicable"])
        self.assertEqual(d["action"], "MANAGE_FUEL")
        self.assertEqual(d["scores"]["MANAGE_FUEL"]["fuel_source"], "observed_fuel_to_finish")
        self.assertGreaterEqual(ft["n_fuel_obs"], 3)

    def test_marginal_fuel_is_eligible(self) -> None:
        hist = _hist(10, tyre_age_at_start=8)
        d = _decide(hist[-1], _pred(), total_laps=59, history=hist)
        ft = d["predictions"]["scoring_inputs"]["fuel_to_finish"]
        self.assertTrue(ft["available"])
        self.assertLess(ft["conservative_margin_laps"], 0.5)
        self.assertGreater(ft["conservative_margin_laps"], -1.0)
        self.assertIn("MANAGE_FUEL", d["applicable"])
        self.assertEqual(d["action"], "MANAGE_FUEL")

    def test_missing_race_distance_does_not_invent_fuel_call(self) -> None:
        cur = _s(10, tyre_age_at_start=8, lap_in_stint=10)
        d = _decide(cur, _pred(), total_laps=None)
        ft = d["predictions"]["scoring_inputs"]["fuel_to_finish"]
        self.assertFalse(ft["available"])
        self.assertEqual(ft["reason"], "missing_race_distance")
        self.assertNotIn("MANAGE_FUEL", d["applicable"])
        self.assertNotEqual(d["action"], "MANAGE_FUEL")
        zero = _decide(cur, _pred(), total_laps=0)
        self.assertEqual(zero["predictions"]["scoring_inputs"]["fuel_to_finish"]["reason"], "missing_race_distance")
        self.assertNotIn("MANAGE_FUEL", zero["applicable"])

    def test_missing_consumption_does_not_invent_fuel_call(self) -> None:
        cur = _s(10, tyre_age_at_start=8, lap_in_stint=10, fuel_consumed_kg=None)
        d = _decide(cur, _pred(), total_laps=70, history=[cur])
        ft = d["predictions"]["scoring_inputs"]["fuel_to_finish"]
        self.assertFalse(ft["available"])
        self.assertEqual(ft["reason"], "missing_consumption_rate")
        self.assertNotIn("MANAGE_FUEL", d["applicable"])
        self.assertNotEqual(d["action"], "MANAGE_FUEL")

    def test_phase5_forecast_fuel_surplus_and_deficit(self) -> None:
        cur = _s(10, tyre_age_at_start=8, lap_in_stint=10)
        surplus = _decide(
            cur,
            _pred(),
            forecast={"available": True, "fuel_margin_laps": 8.0},
            total_laps=70,
        )
        self.assertEqual(surplus["predictions"]["scoring_inputs"]["fuel_to_finish"]["source"], "phase5_forecast")
        self.assertNotIn("MANAGE_FUEL", surplus["applicable"])
        deficit = _decide(
            cur,
            _pred(),
            forecast={"available": True, "fuel_margin_laps": -1.0},
            total_laps=50,
        )
        self.assertEqual(deficit["action"], "MANAGE_FUEL")
        self.assertEqual(deficit["scores"]["MANAGE_FUEL"]["fuel_source"], "phase5_forecast")

    def test_legacy_manage_fuel_keeps_spike_ratio(self) -> None:
        cur = _s(10, tyre_age_at_start=8, lap_in_stint=10, fuel_consumed_kg=1.2)
        pred = _pred(naive_rolling_next_fuel_kg=1.80, next_fuel_kg=1.10)
        d = _decide(cur, pred, config=EngineConfig(mode_rules=MODE_RULES_LEGACY))
        self.assertEqual(d["scores"]["MANAGE_FUEL"]["fuel_source"], "naive_rolling")
        self.assertAlmostEqual(d["scores"]["MANAGE_FUEL"]["predicted_over_current_ratio"], 1.5)
        self.assertEqual(d["action"], "MANAGE_FUEL")

    def test_attack_observed_trend_ignores_ridge(self) -> None:
        cur = _s(
            10,
            tyre_age_at_start=8,
            lap_in_stint=10,
            end_position=4,
            lap_time_ms=79_600,
            pace_delta_from_stint_baseline_ms=-400.0,
            delta_previous_lap_ms=-200.0,
        )
        pred = _pred(next_lap_time_ms=70_000.0, naive_next_lap_time_ms=79_600.0)
        gaps = GapContext(avg_delta_to_front_ms=200.0)
        ridge = _decide(cur, pred, gaps=gaps, config=EngineConfig(mode_prediction_source=MODE_SOURCE_RIDGE))
        self.assertEqual(ridge["scores"]["ATTACK"]["pace_source"], "observed_stint_baseline")
        self.assertAlmostEqual(ridge["scores"]["ATTACK"]["pace_component"], 0.4)
        self.assertNotEqual(ridge["scores"]["ATTACK"]["pace_source"], "ridge")

    def test_attack_flyer_does_not_count_as_overtaking_pace(self) -> None:
        cur = _s(
            10,
            tyre_age_at_start=8,
            lap_in_stint=10,
            end_position=4,
            lap_time_ms=79_200,
            pace_delta_from_stint_baseline_ms=-400.0,
            delta_previous_lap_ms=-900.0,
        )
        gaps = GapContext(avg_delta_to_front_ms=200.0)
        d = _decide(cur, _pred(naive_next_lap_time_ms=79_200.0), gaps=gaps)
        self.assertEqual(d["scores"]["ATTACK"]["pace_source"], "single_lap_flyer")
        self.assertAlmostEqual(d["scores"]["ATTACK"]["pace_component"], 0.0)
        self.assertGreater(d["scores"]["ATTACK"]["close_component"], 0.5)
        self.assertEqual(d["action"], "ATTACK")

    def test_noisy_lap_times_do_not_create_attack_pace(self) -> None:
        cur = _s(
            8,
            tyre_age_at_start=6,
            lap_in_stint=8,
            end_position=4,
            lap_time_ms=80_040,
            pace_delta_from_stint_baseline_ms=-80.0,
            delta_previous_lap_ms=-40.0,
        )
        gaps = GapContext(avg_delta_to_front_ms=200.0)
        d = _decide(cur, _pred(), gaps=gaps)
        self.assertEqual(d["scores"]["ATTACK"]["pace_source"], "observed_stint_baseline")
        self.assertAlmostEqual(d["scores"]["ATTACK"]["pace_component"], 0.0)
        self.assertGreater(d["scores"]["ATTACK"]["close_component"], 0.5)

    def test_attack_keeps_position_and_gap_conditions(self) -> None:
        leader = _s(10, end_position=1, lap_in_stint=10, pace_delta_from_stint_baseline_ms=-400.0)
        acts = applicable_actions(leader, _pred(), GapContext(avg_delta_to_front_ms=200.0))
        self.assertNotIn("ATTACK", acts)
        far = _s(
            10,
            tyre_age_at_start=8,
            lap_in_stint=10,
            end_position=4,
            pace_delta_from_stint_baseline_ms=-400.0,
            delta_previous_lap_ms=-200.0,
        )
        d = _decide(far, _pred(), gaps=GapContext(avg_delta_to_front_ms=5_000.0))
        self.assertAlmostEqual(d["scores"]["ATTACK"]["close_component"], 0.0)
        self.assertGreater(d["scores"]["ATTACK"]["pace_component"], 0.0)
        self.assertNotEqual(d["action"], "ATTACK")

    def test_early_stint_tyres_need_enough_wear_observations(self) -> None:
        short = _hist(2, wear_delta_avg=3.5)
        d_short = _decide(short[-1], _pred(naive_next_wear_delta=3.5), history=short)
        self.assertEqual(count_valid_wear_obs(short[-1], short), 2)
        self.assertNotIn("MANAGE_TYRES", d_short["applicable"])
        self.assertNotEqual(d_short["action"], "MANAGE_TYRES")
        enough = _hist(3, wear_delta_avg=3.5)
        d_ok = _decide(enough[-1], _pred(naive_next_wear_delta=3.5), history=enough)
        self.assertGreaterEqual(count_valid_wear_obs(enough[-1], enough), 3)
        self.assertIn("MANAGE_TYRES", d_ok["applicable"])
        self.assertEqual(d_ok["action"], "MANAGE_TYRES")

    def test_urgent_tyre_wear_bypasses_observation_guard(self) -> None:
        cur = _s(1, tyre_age_at_start=0, lap_in_stint=1, wear_delta_avg=5.0)
        d = _decide(cur, _pred(naive_next_wear_delta=1.2), history=[cur])
        self.assertEqual(count_valid_wear_obs(cur, [cur]), 1)
        self.assertIn("MANAGE_TYRES", d["applicable"])
        self.assertEqual(d["scores"]["MANAGE_TYRES"]["wear_source"], "observed_urgent_wear")
        self.assertEqual(d["action"], "MANAGE_TYRES")

    def test_phase5_box_still_wins_under_v3_rules(self) -> None:
        hist = _hist(20, tyre_age_at_start=22, lap_in_stint=20, wear_delta_avg=3.5)
        cur = hist[-1]
        strategy = {"available": True, "box_this_lap": True, "box_now_vs_stay_s": -4.0}
        d = _decide(
            cur,
            _pred(naive_next_wear_delta=3.5, next_wear_delta=3.5),
            strategy=strategy,
            forecast={"available": True, "fuel_margin_laps": -2.0},
            total_laps=70,
            history=hist,
        )
        self.assertEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase5_strategy_sim")
        self.assertEqual(d["engine_version"], ENGINE_VERSION)
        self.assertEqual(EngineConfig().mode_rules, MODE_RULES_V3)

    def test_early_fuel_samples_are_not_projected(self) -> None:
        hist = _hist(2, tyre_age_at_start=1)
        d = _decide(hist[-1], _pred(), total_laps=70, history=hist)
        ft = d["predictions"]["scoring_inputs"]["fuel_to_finish"]
        self.assertFalse(ft["available"])
        self.assertEqual(ft["reason"], "insufficient_consumption_samples")
        self.assertNotIn("MANAGE_FUEL", d["applicable"])

    def test_critical_remaining_fuel_bypasses_observation_guard(self) -> None:
        cur = _s(1, tyre_age_at_start=0, lap_in_stint=1, fuel_at_end_kg=1.5, fuel_consumed_kg=1.2)
        d = _decide(cur, _pred(), total_laps=50, history=[cur])
        ft = d["predictions"]["scoring_inputs"]["fuel_to_finish"]
        self.assertTrue(ft["available"])
        self.assertEqual(ft["source"], "observed_fuel_to_finish_critical")
        self.assertIn("MANAGE_FUEL", d["applicable"])
        self.assertEqual(d["action"], "MANAGE_FUEL")

    def test_fuel_to_finish_helper_documents_reserve(self) -> None:
        hist = _hist(5, fuel_at_end_kg=13.2, fuel_consumed_kg=1.2)
        cfg = EngineConfig()
        out = fuel_to_finish(hist[-1], cfg, {"recent_fuel_mean_kg": 1.2}, None, 20, hist)
        self.assertEqual(out["source"], "observed_fuel_to_finish")
        expected = 13.2 / 1.2 - 15 - cfg.fuel_reserve_laps
        self.assertAlmostEqual(out["conservative_margin_laps"], expected)
        self.assertEqual(cfg.fuel_rate_safety, 1.00)
        self.assertEqual(cfg.fuel_reserve_laps, 0.5)
        self.assertEqual(cfg.fuel_min_obs, 3)


class FallbackBoxTests(unittest.TestCase):
    def test_missing_phase5_suppresses_optional_box(self) -> None:
        cur = _s(20, tyre_age_at_start=22, lap_in_stint=20, end_position=5, wear_avg_end=35.0)
        pred = _pred(next_wear_delta=3.6, naive_next_wear_delta=3.6)
        d = _decide(cur, pred)
        self.assertNotEqual(d["action"], "BOX")
        self.assertNotIn("BOX", d["applicable"])
        self.assertEqual(d["box_source"], "phase4_degraded_no_optional")
        self.assertTrue(d["degraded_mode"]["active"])
        self.assertTrue(d["degraded_mode"]["optional_box_suppressed"])
        self.assertEqual(d["degraded_mode"]["box_policy"], BOX_FALLBACK_DEGRADED)
        self.assertFalse(d["degraded_mode"]["measured_pit_loss_used"])

    def test_missing_race_distance_is_degraded_not_optional_box(self) -> None:
        hist = _hist(20, tyre_age_at_start=22, lap_in_stint=20, wear_avg_end=35.0)
        pred = _pred(next_wear_delta=3.6)
        d = _decide(
            hist[-1],
            pred,
            strategy={"available": False, "reason": "total laps unknown"},
            total_laps=None,
            history=hist,
        )
        self.assertNotEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase4_degraded_no_optional")
        self.assertEqual(d["degraded_mode"]["reason"], "phase5_unavailable")

    def test_critical_tyre_wear_boxes_without_phase5(self) -> None:
        cur = _s(12, tyre_age_at_start=11, lap_in_stint=12, wear_avg_end=72.0, wear_delta_avg=1.2)
        d = _decide(cur, _pred(next_wear_delta=1.3, naive_next_wear_delta=1.2))
        self.assertEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase4_critical_tyre")
        self.assertIn("BOX", d["applicable"])
        self.assertTrue(d["degraded_mode"]["critical_tyre"])
        self.assertFalse(d["degraded_mode"]["optional_box_suppressed"])
        self.assertGreater(d["scores"]["BOX"]["total"], 0)

    def test_pit_entry_before_finish_rejects_flag_lap(self) -> None:
        cur = _s(66, wear_avg_end=72.0)
        self.assertFalse(pit_entry_before_finish(cur, 66))
        self.assertFalse(pit_entry_before_finish(_s(65), 66))
        self.assertTrue(pit_entry_before_finish(_s(64), 66))
        self.assertTrue(pit_entry_before_finish(cur, None))
        self.assertTrue(pit_entry_before_finish(cur, 0))

    def test_critical_tyre_does_not_box_after_the_flag(self) -> None:
        cur = _s(66, tyre_age_at_start=40, lap_in_stint=41, wear_avg_end=79.0, wear_delta_avg=2.0)
        d = _decide(cur, _pred(), total_laps=66, history=_hist(66, wear_avg_end=79.0))
        self.assertNotEqual(d["action"], "BOX")
        self.assertNotIn("BOX", d["applicable"])

    def test_critical_tyre_does_not_box_for_last_racing_lap(self) -> None:
        cur = _s(65, tyre_age_at_start=39, lap_in_stint=40, wear_avg_end=74.0)
        d = _decide(cur, _pred(), total_laps=66)
        self.assertNotEqual(d["action"], "BOX")
        self.assertNotIn("BOX", d["applicable"])

    def test_phase5_optional_box_suppressed_when_entry_is_the_flag(self) -> None:
        cur = _s(65, tyre_age_at_start=22, lap_in_stint=20, wear_avg_end=35.0)
        strategy = {"available": True, "box_this_lap": True, "box_now_vs_stay_s": -8.0}
        d = _decide(cur, _pred(), strategy=strategy, total_laps=66)
        self.assertNotEqual(d["action"], "BOX")
        self.assertNotIn("BOX", d["applicable"])

    def test_mandatory_box_suppressed_when_entry_cannot_occur_before_finish(self) -> None:
        cur = _s(65, tyre_age_at_start=22, lap_in_stint=20)
        strategy = {
            "available": True,
            "box_this_lap": True,
            "box_now_vs_stay_s": -1.2,
            "mandatory_stop": True,
            "call_reason": "mandatory",
        }
        d = _decide(cur, _pred(), strategy=strategy, total_laps=66)
        self.assertNotEqual(d["action"], "BOX")
        self.assertNotIn("BOX", d["applicable"])

    def test_last_executable_stop_still_allows_optional_strategy_box(self) -> None:
        cur = _s(64, tyre_age_at_start=22, lap_in_stint=20, wear_avg_end=35.0)
        strategy = {"available": True, "box_this_lap": True, "box_now_vs_stay_s": -2.5}
        d = _decide(cur, _pred(), strategy=strategy, total_laps=66)
        self.assertEqual(d["action"], "BOX")
        self.assertIn("BOX", d["applicable"])

    def test_last_executable_stop_still_allows_mandatory_repair_and_cliff(self) -> None:
        cur = _s(64, tyre_age_at_start=22, lap_in_stint=20, wear_avg_end=74.0)
        mandatory = {
            "available": True,
            "box_this_lap": True,
            "box_now_vs_stay_s": -1.2,
            "mandatory_stop": True,
            "call_reason": "mandatory",
        }
        d_m = _decide(cur, _pred(), strategy=mandatory, total_laps=66)
        self.assertEqual(d_m["action"], "BOX")
        repair = {
            "available": True,
            "box_this_lap": True,
            "box_now_vs_stay_s": -3.0,
            "repair_front_wing": True,
            "repair_reasons": ["Front wing 60%"],
        }
        d_r = _decide(cur, _pred(), strategy=repair, total_laps=66)
        self.assertEqual(d_r["action"], "BOX")
        d_c = _decide(cur, _pred(), total_laps=66, history=_hist(64, wear_avg_end=74.0))
        self.assertEqual(d_c["action"], "BOX")
        self.assertEqual(d_c["box_source"], "phase4_critical_tyre")

    def test_unknown_total_laps_does_not_suppress_cliff_box(self) -> None:
        cur = _s(66, tyre_age_at_start=40, lap_in_stint=41, wear_avg_end=79.0, wear_delta_avg=2.0)
        d = _decide(cur, _pred(), total_laps=None, history=_hist(66, wear_avg_end=79.0))
        self.assertEqual(d["action"], "BOX")
        self.assertIn("BOX", d["applicable"])

    def test_damage_repair_suppressed_when_entry_is_the_flag(self) -> None:
        cur = _s(65, tyre_age_at_start=8, lap_in_stint=10)
        strategy = {
            "available": True,
            "box_this_lap": True,
            "box_now_vs_stay_s": -3.0,
            "repair_front_wing": True,
            "repair_reasons": ["Front wing 60%"],
        }
        d = _decide(cur, _pred(), strategy=strategy, total_laps=66)
        self.assertNotEqual(d["action"], "BOX")
        self.assertNotIn("BOX", d["applicable"])

    def test_mandatory_pit_still_boxes_via_phase5(self) -> None:
        cur = _s(20, tyre_age_at_start=22, lap_in_stint=20)
        strategy = {
            "available": True,
            "box_this_lap": True,
            "box_now_vs_stay_s": -1.2,
            "mandatory_stop": True,
            "call_reason": "mandatory",
        }
        d = _decide(cur, _pred(), strategy=strategy)
        self.assertEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase5_strategy_sim")
        self.assertTrue(d["degraded_mode"]["strategy_safety_box"])
        self.assertFalse(d["degraded_mode"]["active"])
        self.assertIn("mandatory", d["reason"])

    def test_mandatory_without_a_stay_comparison_still_boxes(self) -> None:
        cur = _s(20, tyre_age_at_start=8, lap_in_stint=8)
        strategy = {
            "available": True,
            "box_this_lap": True,
            "box_now_vs_stay_s": None,
            "mandatory_stop": True,
            "call_reason": "mandatory",
        }
        d = _decide(cur, _pred(), strategy=strategy, total_laps=66)
        self.assertEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase5_strategy_sim")
        self.assertIn("no legal stay-out plan", d["reason"])

    def test_mandatory_without_a_stay_comparison_does_not_box_on_the_final_lap(self) -> None:
        cur = _s(65, tyre_age_at_start=20, lap_in_stint=20)
        strategy = {
            "available": True,
            "box_this_lap": True,
            "box_now_vs_stay_s": None,
            "mandatory_stop": True,
            "call_reason": "mandatory",
        }
        d = _decide(cur, _pred(), strategy=strategy, total_laps=66)
        self.assertNotEqual(d["action"], "BOX")
        self.assertNotIn("BOX", d["applicable"])

    def test_mandatory_pit_bypasses_early_stint_guard(self) -> None:
        cur = _s(2, tyre_age_at_start=1, lap_in_stint=2)
        strategy = {
            "available": True,
            "box_this_lap": True,
            "box_now_vs_stay_s": -0.8,
            "mandatory_stop": True,
            "call_reason": "mandatory",
        }
        d = _decide(cur, _pred(), strategy=strategy)
        self.assertEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase5_strategy_sim")

    def test_damage_repair_still_boxes_via_phase5(self) -> None:
        cur = _s(10, tyre_age_at_start=8, lap_in_stint=10)
        strategy = {
            "available": True,
            "box_this_lap": True,
            "box_now_vs_stay_s": -3.0,
            "repair_front_wing": True,
            "repair_reasons": ["Front wing 60%"],
        }
        d = _decide(cur, _pred(), strategy=strategy)
        self.assertEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase5_strategy_sim")
        self.assertTrue(d["degraded_mode"]["strategy_safety_box"])

    def test_phase5_box_priority_over_degraded_policy(self) -> None:
        cur = _s(20, tyre_age_at_start=22, lap_in_stint=20, wear_avg_end=35.0)
        strategy = {"available": True, "box_this_lap": True, "box_now_vs_stay_s": -4.0}
        d = _decide(cur, _pred(next_wear_delta=3.6), strategy=strategy)
        self.assertEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase5_strategy_sim")
        self.assertAlmostEqual(d["scores"]["BOX"]["total"], 4.0)
        self.assertFalse(d["degraded_mode"]["active"])

    def test_phase5_stay_out_not_overridden_by_ridge_wear(self) -> None:
        cur = _s(20, tyre_age_at_start=22, lap_in_stint=20, wear_avg_end=35.0)
        strategy = {"available": True, "box_this_lap": False, "box_now_vs_stay_s": 2.0}
        d = _decide(cur, _pred(next_wear_delta=3.6), strategy=strategy)
        self.assertNotEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase5_strategy_sim")

    def test_radio_message_keeps_confidence_field(self) -> None:
        from telemetry.race_engineer_message import format_race_engineer_message

        cur = _s(10, tyre_age_at_start=8, lap_in_stint=10)
        d = _decide(cur, _pred(**_eval_ok()))
        self.assertIn("confidence", d)
        self.assertFalse(d["confidence_is_probability"])
        msg = format_race_engineer_message(
            processed_lap=10,
            state={"track": "Alpha", "position": {"end": 4}},
            decision=d,
        )
        self.assertIn("quality indicator, not a probability", msg)
        self.assertRegex(msg, r"(LOW|MEDIUM|HIGH)")


if __name__ == "__main__":
    unittest.main()
