"""PHASE 4 ML layer: leakage, split, targets, NULL, determinism, JSON."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.ml_models import (  # noqa: E402
    CALENDAR_TRACK_ORDER,
    FEATURE_COLUMNS,
    FORBIDDEN_FEATURE_TOKENS,
    MLSample,
    build_samples,
    causal_history,
    evaluate_split,
    extract_features,
    filter_valid,
    fit_bundle,
    holdout_session_groups,
    predict_bundle,
    run_loro,
)
from telemetry.race_state import LapSnapshot  # noqa: E402


def _s(n: int, **kwargs) -> LapSnapshot:
    base = dict(
        session_uid=1,
        vehicle_idx=21,
        lap_number=n,
        track="Alpha",
        lap_time_ms=80_000 + 30 * n,
        is_outlap=False,
        is_inlap=False,
        compound_at_start=17,
        tyre_age_at_start=n - 1,
        fuel_at_start_kg=70.0 - 1.2 * (n - 1),
        fuel_at_end_kg=70.0 - 1.2 * n,
        fuel_consumed_kg=1.2,
        delta_previous_lap_ms=30 if n > 1 else None,
        rolling_mean_3_lap_ms=80_000.0 if n >= 3 else None,
        rolling_median_3_lap_ms=80_000.0 if n >= 3 else None,
        rolling_mean_5_lap_ms=80_000.0 if n >= 5 else None,
        pace_delta_from_stint_baseline_ms=20.0 if n >= 3 else None,
        stint_id=1,
        lap_in_stint=n,
        wear_avg_start=8.0 + 1.1 * (n - 1),
        wear_avg_end=8.0 + 1.1 * n,
        wear_delta_avg=1.1,
        pit_this_lap=False,
        had_safety_car=False,
        start_position=4,
        end_position=4,
        positions_gained=0,
        weather=0,
        track_temperature=30,
        air_temperature=22,
        total_damage_delta=0.0,
        any_tyre_damage_increase=False,
        max_g_force_lat=4.0,
        min_g_force_long=-3.0,
    )
    base.update(kwargs)
    return LapSnapshot(**base)  # type: ignore[arg-type]


def _stint(uid: int, track: str, n: int = 14, time0: int = 80_000) -> list[LapSnapshot]:
    return [
        _s(
            i,
            session_uid=uid,
            track=track,
            lap_time_ms=time0 + 25 * i,
            fuel_consumed_kg=1.1 + 0.01 * i,
            wear_delta_avg=1.0 + 0.03 * i,
        )
        for i in range(1, n + 1)
    ]


class FeatureSchemaTests(unittest.TestCase):
    def test_no_forbidden_tokens(self) -> None:
        joined = " ".join(c.lower() for c in FEATURE_COLUMNS)
        for tok in FORBIDDEN_FEATURE_TOKENS:
            self.assertNotIn(tok, joined)

    def test_causal_history_drops_future(self) -> None:
        hist = _stint(1, "Alpha", 8)
        seen = causal_history(hist, 3)
        self.assertEqual([s.lap_number for s in seen], [1, 2, 3])


class LeakageTests(unittest.TestCase):
    def test_mutating_next_lap_does_not_change_features(self) -> None:
        hist = _stint(1, "Alpha", 10)
        current = hist[4]  # lap 5
        a = extract_features(current, hist)
        hist_mut = list(hist)
        nxt = hist[5]
        hist_mut[5] = _s(
            nxt.lap_number,
            session_uid=nxt.session_uid,
            track=nxt.track,
            lap_time_ms=999_999,
            wear_delta_avg=50.0,
            fuel_consumed_kg=9.9,
            pit_this_lap=True,
            is_inlap=True,
        )
        b = extract_features(current, hist_mut)
        self.assertEqual(a, b)

    def test_features_ignore_trailing_history(self) -> None:
        hist = _stint(1, "Alpha", 12)
        current = hist[3]
        prefix = hist[:4]
        self.assertEqual(extract_features(current, prefix), extract_features(current, hist))


class TargetConstructionTests(unittest.TestCase):
    def test_next_lap_time_is_l_plus_one(self) -> None:
        hist = _stint(1, "Alpha", 10)
        samples = build_samples(hist)
        by_lap = {s.lap_number: s for s in samples}
        self.assertTrue(by_lap[4].valid_lap_time)
        self.assertEqual(by_lap[4].y_next_lap_time_ms, float(hist[4].lap_time_ms))  # lap 5

    def test_last_lap_has_no_valid_target(self) -> None:
        hist = _stint(1, "Alpha", 8)
        samples = build_samples(hist)
        last = [s for s in samples if s.lap_number == 8][0]
        self.assertFalse(last.valid_lap_time)
        self.assertFalse(last.valid_wear)
        self.assertFalse(last.valid_fuel)
        self.assertIsNone(last.y_next_lap_time_ms)
        self.assertFalse(last.has_next)

    def test_pit_next_lap_is_not_a_lap_time_target(self) -> None:
        hist = _stint(1, "Alpha", 8)
        hist[4] = _s(5, pit_this_lap=True, is_inlap=True, lap_time_ms=95_000, wear_delta_avg=-30.0)
        samples = {s.lap_number: s for s in build_samples(hist)}
        self.assertFalse(samples[4].valid_lap_time)
        self.assertFalse(samples[4].valid_wear)
        self.assertFalse(samples[4].valid_fuel)

    def test_null_next_time_excluded(self) -> None:
        hist = _stint(1, "Alpha", 6)
        hist[3] = _s(4, lap_time_ms=None)
        samples = {s.lap_number: s for s in build_samples(hist)}
        self.assertFalse(samples[3].valid_lap_time)


class SplitTests(unittest.TestCase):
    def test_loro_no_session_overlap(self) -> None:
        snaps = _stint(11, "Alpha", 12, 80_000) + _stint(22, "Beta", 12, 90_000)
        samples = build_samples(snaps)
        loro = run_loro(samples)
        self.assertEqual(loro["n_folds"], 2)
        for fold in loro["folds"]:
            train = set(fold.bundle.train_session_uids)
            self.assertNotIn(fold.test_session_uid, train)
            evaluate_split(
                fold.bundle,
                [s for s in samples if s.session_uid == fold.test_session_uid],
                split_label="check",
            )

    def test_holdout_calendar_groups(self) -> None:
        samples: list[MLSample] = []
        for i, track in enumerate(CALENDAR_TRACK_ORDER, start=1):
            samples.append(
                MLSample(
                    session_uid=1000 + i,
                    vehicle_idx=21,
                    lap_number=1,
                    track=track,
                    compound_at_start=17,
                    features={c: 1.0 for c in FEATURE_COLUMNS},
                    valid_lap_time=True,
                    y_next_lap_time_ms=80_000.0,
                )
            )
        g = holdout_session_groups(samples)
        self.assertEqual(len(g["train"]), 5)
        self.assertEqual(len(g["val"]), 1)
        self.assertEqual(len(g["test"]), 1)
        val_tracks = {s.track for s in samples if s.session_uid in g["val"]}
        test_tracks = {s.track for s in samples if s.session_uid in g["test"]}
        self.assertEqual(val_tracks, {"Miami"})
        self.assertEqual(test_tracks, {"Montreal"})
        self.assertFalse(set(g["train"]) & set(g["val"]))
        self.assertFalse(set(g["train"]) & set(g["test"]))
        self.assertFalse(set(g["val"]) & set(g["test"]))


class ModelTests(unittest.TestCase):
    def test_determinism_and_json(self) -> None:
        snaps = _stint(11, "Alpha", 14, 80_000) + _stint(22, "Beta", 14, 91_000)
        samples = filter_valid(build_samples(snaps), "next_lap_time_ms")
        train = [s for s in samples if s.session_uid == 11]
        test = [s for s in samples if s.session_uid == 22]
        a = fit_bundle(train)
        b = fit_bundle(train)
        pa = predict_bundle(a, test[3])
        pb = predict_bundle(b, test[3])
        self.assertEqual(pa["next_lap_time_ms"], pb["next_lap_time_ms"])
        json.dumps(pa)
        self.assertNotIn(22, a.train_session_uids)
        self.assertIsInstance(pa["next_lap_time_ms"], float)
        self.assertEqual(pa["session_uid"], "22")


if __name__ == "__main__":
    unittest.main()
