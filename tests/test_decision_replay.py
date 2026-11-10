"""PHASE 4 replay: temporal order, decision/eval split, no future in the engine."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.decision_engine import (  # noqa: E402
    MODE_SOURCE_RIDGE,
    EngineConfig,
    GapContext,
    always_stay_out,
)
from telemetry.decision_eval import attach_evaluation, historical_strategy, observed_outcome  # noqa: E402
from telemetry.decision_replay import compare_fallback_box, replay_car  # noqa: E402
from telemetry.ml_models import (  # noqa: E402
    build_samples,
    extract_features,
    fit_bundle,
)
from telemetry.race_state import LapSnapshot, build_race_state  # noqa: E402


def _s(n: int, **kwargs) -> LapSnapshot:
    base = dict(
        session_uid=1,
        vehicle_idx=21,
        lap_number=n,
        track="Alpha",
        lap_time_ms=80_000 + 40 * n,
        is_outlap=False,
        is_inlap=False,
        compound_at_start=17,
        tyre_age_at_start=n - 1,
        fuel_at_start_kg=70.0 - 1.15 * (n - 1),
        fuel_at_end_kg=70.0 - 1.15 * n,
        fuel_consumed_kg=1.15,
        delta_previous_lap_ms=40 if n > 1 else None,
        rolling_mean_3_lap_ms=80_200.0 if n >= 3 else None,
        rolling_median_3_lap_ms=80_200.0 if n >= 3 else None,
        rolling_mean_5_lap_ms=80_200.0 if n >= 5 else None,
        pace_delta_from_stint_baseline_ms=10.0 if n >= 3 else None,
        stint_id=1,
        lap_in_stint=n,
        wear_avg_start=6.0 + n,
        wear_avg_end=7.0 + n,
        wear_delta_avg=1.05,
        pit_this_lap=False,
        had_safety_car=False,
        start_position=3,
        end_position=3,
        positions_gained=0,
        weather=0,
        track_temperature=28,
        air_temperature=20,
    )
    base.update(kwargs)
    return LapSnapshot(**base)  # type: ignore[arg-type]


def _stint(uid: int, track: str, n: int, time0: int) -> list[LapSnapshot]:
    return [
        _s(i, session_uid=uid, track=track, lap_time_ms=time0 + 30 * i, wear_delta_avg=1.0 + 0.02 * i)
        for i in range(1, n + 1)
    ]


class TemporalTests(unittest.TestCase):
    def test_replay_is_lap_ordered(self) -> None:
        train = _stint(11, "Alpha", 14, 80_000)
        test = _stint(22, "Beta", 12, 90_000)
        bundle = fit_bundle(build_samples(train))
        rows = replay_car(test, bundle, {})
        laps = [r["lap_number"] for r in rows]
        self.assertEqual(laps, list(range(1, 13)))
        self.assertEqual(laps, sorted(laps))

    def test_state_at_l_matches_prefix_only(self) -> None:
        hist = _stint(1, "Alpha", 10, 80_000)
        current = hist[4]
        prefix = hist[:5]
        self.assertEqual(
            build_race_state(current, prefix)["fuel"]["recent_mean_consumed_kg"],
            build_race_state(current, hist)["fuel"]["recent_mean_consumed_kg"],
        )


class EvalSeparationTests(unittest.TestCase):
    def test_evaluation_not_in_raw_decision_path(self) -> None:
        train = _stint(11, "Alpha", 14, 80_000)
        test = _stint(22, "Beta", 10, 90_000)
        bundle = fit_bundle(build_samples(train))
        rows = replay_car(test, bundle, {})
        self.assertTrue(rows)
        for r in rows:
            self.assertIn("evaluation", r)
            self.assertIn("action", r)
            self.assertIn("historical_strategy", r["evaluation"])
            self.assertEqual(r["baseline_always_stay_out"], always_stay_out(test[r["lap_number"] - 1]))

    def test_attach_evaluation_uses_future_only_after(self) -> None:
        hist = _stint(1, "Alpha", 8, 80_000)
        hist[5] = _s(6, pit_this_lap=True, is_inlap=True, lap_time_ms=98_000)
        current = hist[4]
        decision = {"action": "STAY_OUT", "lap_number": 5, "confidence": 0.4}
        self.assertNotIn("evaluation", decision)
        ev = attach_evaluation(decision, current, hist)
        self.assertTrue(ev["evaluation"]["next_pit"])
        self.assertEqual(ev["evaluation"]["historical_strategy"], "HISTORICAL_BOX")
        self.assertNotIn("evaluation", decision)

    def test_historical_strategy_not_a_feature(self) -> None:
        hist = _stint(1, "Alpha", 6, 80_000)
        feats = extract_features(hist[2], hist)
        self.assertNotIn("historical_strategy", feats)
        self.assertEqual(historical_strategy(hist[2], hist[3]), "HISTORICAL_STAY_OUT")

    def test_observed_outcome_sees_next_time(self) -> None:
        hist = _stint(1, "Alpha", 6, 80_000)
        obs = observed_outcome(hist[1], hist)
        self.assertEqual(obs["next_lap_time_ms"], hist[2].lap_time_ms)
        self.assertTrue(obs["next_green"])


class FutureIsolationTests(unittest.TestCase):
    def test_changing_future_does_not_change_action_at_l(self) -> None:
        train = _stint(11, "Alpha", 14, 80_000)
        bundle = fit_bundle(build_samples(train))
        test_a = _stint(22, "Beta", 10, 90_000)
        test_b = list(test_a)
        test_b[6] = _s(
            7,
            session_uid=22,
            track="Beta",
            lap_time_ms=120_000,
            pit_this_lap=True,
            is_inlap=True,
            wear_delta_avg=-25.0,
        )
        rows_a = replay_car(test_a, bundle, {})
        rows_b = replay_car(test_b, bundle, {})
        # Lap 6 (index 5) is before the mutated lap 7.
        self.assertEqual(rows_a[5]["action"], rows_b[5]["action"])
        self.assertEqual(
            rows_a[5]["predictions"]["next_lap_time_ms"],
            rows_b[5]["predictions"]["next_lap_time_ms"],
        )
        # Evaluation of lap 6 may differ because L+1 changed.
        self.assertNotEqual(
            rows_a[5]["evaluation"]["next_lap_time_ms"],
            rows_b[5]["evaluation"]["next_lap_time_ms"],
        )


class GapOptionalTests(unittest.TestCase):
    def test_missing_gaps_do_not_crash(self) -> None:
        train = _stint(11, "Alpha", 12, 80_000)
        test = _stint(22, "Beta", 8, 90_000)
        bundle = fit_bundle(build_samples(train))
        rows = replay_car(test, bundle, {})
        self.assertEqual(len(rows), 8)
        empty = GapContext()
        self.assertIsNone(empty.avg_delta_to_front_ms)


class NaiveScoringReplayTests(unittest.TestCase):
    def test_replay_keeps_ridge_fields_while_scoring_naive(self) -> None:
        train = _stint(11, "Alpha", 14, 80_000)
        test = _stint(22, "Beta", 10, 90_000)
        bundle = fit_bundle(build_samples(train))
        naive_rows = replay_car(test, bundle, {})
        ridge_rows = replay_car(test, bundle, {}, EngineConfig(mode_prediction_source=MODE_SOURCE_RIDGE))
        self.assertEqual(len(naive_rows), len(ridge_rows))
        for row in naive_rows:
            preds = row["predictions"]
            self.assertIn("next_lap_time_ms", preds)
            self.assertIn("naive_next_lap_time_ms", preds)
            self.assertIn("naive_rolling_next_fuel_kg", preds)
            self.assertEqual(preds["mode_prediction_source"], "naive")
            if row["action"] != "NOT_AVAILABLE":
                self.assertIn(
                    preds["scoring_inputs"]["pace_source"],
                    {"naive_previous", "observed_lap_time"},
                )
        for row in ridge_rows:
            self.assertEqual(row["predictions"]["mode_prediction_source"], "ridge")
        for row in naive_rows:
            self.assertEqual(row["confidence_kind"], "quality_indicator")
            self.assertFalse(row["confidence_is_probability"])
            self.assertNotEqual(row["box_source"], "phase4_heuristic")


class FallbackBoxReplayTests(unittest.TestCase):
    def test_compare_fallback_box_reports_policy_delta(self) -> None:
        train = _stint(11, "Alpha", 16, 80_000)
        test = _stint(22, "Beta", 14, 90_000)
        bundle = fit_bundle(build_samples(train))
        folds = {22: SimpleNamespace(bundle=bundle)}
        out = compare_fallback_box(test, folds, {})
        self.assertEqual(out["n_evaluated_laps"], 14)
        self.assertEqual(out["after_box_fallback"], "degraded_no_optional")
        self.assertIn("n_box_before", out)
        self.assertIn("n_box_after", out)
        self.assertIn("No remaining-race-time counterfactual", " ".join(out["notes"]))


if __name__ == "__main__":
    unittest.main()
