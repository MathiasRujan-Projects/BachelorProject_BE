"""PHASE 5 forecast: rollout maths, leakage, horizon targets, LORO, persistence."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.race_state import LapSnapshot  # noqa: E402
from telemetry.strategy_model import (  # noqa: E402
    FUEL_EFFECT_MS_PER_KG,
    build_state,
    evaluate_loro,
    fit_prior,
    forecast,
    horizon_target,
    load_prior,
    recent_weighted_mean,
    save_prior,
)

BURN_KG = 1.5
FUEL0_KG = 100.0


def _race(
    uid: int,
    track: str,
    n: int = 40,
    *,
    base_ms: float = 80_000.0,
    slope_ms: float = 60.0,
    wear_rate: float = 1.2,
    compound: int = 18,
    pit_after: int | None = None,
    jitter_ms: float = 0.0,
) -> list[LapSnapshot]:
    """Lap time = base + fuel effect + slope * tyre age (+ alternating jitter)."""
    laps: list[LapSnapshot] = []
    stint, age, wear = 1, 0, 0.0
    for i in range(1, n + 1):
        pit = pit_after is not None and i == pit_after
        fuel_start = FUEL0_KG - BURN_KG * (i - 1)
        fuel_end = fuel_start - BURN_KG
        fuel_mid = (fuel_start + fuel_end) / 2
        lap_ms = base_ms + FUEL_EFFECT_MS_PER_KG * fuel_mid + slope_ms * age
        lap_ms += jitter_ms if i % 2 else -jitter_ms
        laps.append(
            LapSnapshot(
                session_uid=uid,
                vehicle_idx=21,
                lap_number=i,
                track=track,
                lap_time_ms=int(round(lap_ms)),
                is_outlap=i == 1 or (pit_after is not None and i == pit_after + 1),
                is_inlap=pit,
                compound_at_start=compound,
                tyre_age_at_start=age,
                fuel_at_start_kg=fuel_start,
                fuel_at_end_kg=fuel_end,
                fuel_consumed_kg=BURN_KG,
                stint_id=stint,
                lap_in_stint=age + 1,
                wear_avg_start=wear,
                wear_avg_end=wear + wear_rate,
                wear_delta_avg=wear_rate,
                pit_this_lap=pit,
                end_position=3,
                weather=0,
                track_temperature=35,
                air_temperature=25,
            )
        )
        wear += wear_rate
        age += 1
        if pit:
            stint, age, wear = stint + 1, 0, 0.0
    return laps


class RolloutTests(unittest.TestCase):
    def test_recovers_known_degradation(self) -> None:
        prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C") + _race(4, "D"))
        test = _race(9, "Z", base_ms=90_000.0)
        current = test[14]  # lap 15
        out = forecast(current, test, prior)
        self.assertTrue(out["available"])
        for h in (1, 10, 20):
            truth = sum(s.lap_time_ms for s in test[15 : 15 + h])
            self.assertAlmostEqual(out["horizons"][str(h)]["cum_time_ms"], truth, delta=1.0 * h)
        self.assertAlmostEqual(out["horizons"]["10"]["wear_end_pct"], test[24].wear_avg_end, places=6)
        self.assertAlmostEqual(out["horizons"]["10"]["fuel_end_kg"], test[24].fuel_at_end_kg, places=6)
        json.dumps(out)

    def test_live_slope_overrides_wrong_prior(self) -> None:
        prior = fit_prior(_race(1, "A", slope_ms=10.0) + _race(2, "B", slope_ms=10.0))
        test = _race(9, "Z", slope_ms=120.0)
        early = build_state(test[4], test, prior)
        late = build_state(test[30], test, prior)
        self.assertLess(abs(late.slope_ms_per_lap - 120.0), abs(early.slope_ms_per_lap - 120.0))
        self.assertGreater(late.slope_ms_per_lap, 90.0)

    def test_wear_rate_follows_live_stint_not_prior(self) -> None:
        prior = fit_prior(_race(1, "A", wear_rate=3.0) + _race(2, "B", wear_rate=3.0))
        test = _race(9, "Z", wear_rate=1.0)
        self.assertAlmostEqual(build_state(test[5], test, prior).wear_rate_pct, 1.0, places=6)

    def test_wear_rate_weights_recent_laps(self) -> None:
        self.assertAlmostEqual(recent_weighted_mean([2.0, 2.0, 2.0], 3.0), 2.0)
        falling = recent_weighted_mean([2.0, 1.8, 1.6, 1.4, 1.2], 3.0)
        self.assertLess(falling, 1.6)
        self.assertGreater(falling, 1.2)
        self.assertIsNone(recent_weighted_mean([], 3.0))

    def test_unavailable_right_after_stop(self) -> None:
        prior = fit_prior(_race(1, "A"))
        test = _race(9, "Z", pit_after=20)
        out = forecast(test[20], test, prior)  # lap 21: out-lap of stint 2, no clean lap yet
        self.assertFalse(out["available"])
        self.assertTrue(forecast(test[22], test, prior)["available"])

    def test_past_race_end_flag(self) -> None:
        prior = fit_prior(_race(1, "A"))
        test = _race(9, "Z")
        out = forecast(test[34], test, prior, total_laps=40)
        self.assertIn("past_race_end", out["horizons"]["10"]["flags"])
        self.assertNotIn("past_race_end", out["horizons"]["3"]["flags"])


class LeakageTests(unittest.TestCase):
    def test_future_laps_do_not_change_forecast(self) -> None:
        prior = fit_prior(_race(1, "A"))
        test = _race(9, "Z")
        a = forecast(test[14], test, prior)
        b = forecast(test[14], test[:15], prior)
        mutated = test[:15] + _race(9, "Z", slope_ms=999.0)[15:]
        c = forecast(test[14], mutated, prior)
        self.assertEqual(a, b)
        self.assertEqual(a, c)


class TargetTests(unittest.TestCase):
    def test_window_must_stay_in_stint_and_race(self) -> None:
        laps = _race(9, "Z", n=30, pit_after=20)
        by_lap = {s.lap_number: s for s in laps}
        self.assertIsNotNone(horizon_target(by_lap[10], by_lap, 9))
        self.assertIsNone(horizon_target(by_lap[10], by_lap, 10))  # lap 20 is the in-lap
        self.assertIsNone(horizon_target(by_lap[25], by_lap, 10))  # past lap 30
        self.assertIsNone(horizon_target(by_lap[1], by_lap, 3))  # out-lap is not green


class LoroTests(unittest.TestCase):
    def test_folds_and_beats_naive_on_degrading_tyres(self) -> None:
        snaps = [
            *_race(1, "A", slope_ms=70.0, jitter_ms=300.0),
            *_race(2, "B", base_ms=85_000.0, slope_ms=60.0, jitter_ms=300.0),
            *_race(3, "C", base_ms=95_000.0, slope_ms=80.0, jitter_ms=300.0),
        ]
        ev = evaluate_loro(snaps, horizons=(3, 10))
        self.assertEqual(ev["n_folds"], 3)
        row = ev["aggregate"]["10"]["cum_time_ms"]
        self.assertGreater(row["n"], 0)
        self.assertTrue(row["phase5_beats_naive_last"])
        json.dumps(ev)


class PersistenceTests(unittest.TestCase):
    def test_save_load_roundtrip(self) -> None:
        prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C") + _race(4, "D"))
        prior.expected_mae = {"10": {"cum_time_ms": 1234.0}}
        test = _race(9, "Z")
        with tempfile.TemporaryDirectory() as tmp:
            save_prior(prior, Path(tmp))
            loaded = load_prior(Path(tmp))
            manifest = json.loads((Path(tmp) / "train_manifest.json").read_text(encoding="utf-8"))
        self.assertIsNotNone(loaded)
        self.assertEqual(forecast(test[14], test, prior), forecast(test[14], test, loaded))
        self.assertEqual(manifest["train_tracks"], ["A", "B", "C", "D"])
        self.assertEqual(loaded.expected_mae["10"]["cum_time_ms"], 1234.0)

    def test_missing_file_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(load_prior(Path(tmp)))


if __name__ == "__main__":
    unittest.main()
