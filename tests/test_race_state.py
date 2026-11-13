"""PHASE 3 race-state engine tests."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.race_state import (  # noqa: E402
    LapSnapshot,
    build_race_state,
    build_race_states,
    group_by_car,
    is_green_lap,
    is_race_stint,
    is_singleton_pit_stint,
    is_wear_reset_plausible,
    recent_fuel_mean_kg,
    to_json,
)


def _s(n: int, **kwargs) -> LapSnapshot:
    base = dict(
        session_uid=1,
        vehicle_idx=21,
        lap_number=n,
        track="Test",
        lap_time_ms=80000 + n,
        is_outlap=False,
        is_inlap=False,
        compound_at_start=17,
        tyre_age_at_start=n - 1,
        fuel_at_start_kg=70.0 - 1.3 * (n - 1),
        fuel_at_end_kg=70.0 - 1.3 * n,
        fuel_consumed_kg=1.3,
        delta_previous_lap_ms=0 if n == 1 else -10,
        rolling_mean_3_lap_ms=None if n < 3 else 80000.0,
        rolling_median_3_lap_ms=None if n < 3 else 80000.0,
        rolling_mean_5_lap_ms=None if n < 5 else 80000.0,
        pace_delta_from_stint_baseline_ms=None if n < 3 else 50.0,
        stint_id=1,
        lap_in_stint=n,
        wear_avg_start=10.0 + n,
        wear_avg_end=11.0 + n,
        wear_delta_avg=1.0,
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


class GreenLapTests(unittest.TestCase):
    def test_default_green(self) -> None:
        self.assertTrue(is_green_lap(_s(5)))

    def test_excludes_missing_time(self) -> None:
        self.assertFalse(is_green_lap(_s(70, lap_time_ms=None)))

    def test_excludes_outlap(self) -> None:
        self.assertFalse(is_green_lap(_s(2, is_outlap=True)))

    def test_excludes_inlap(self) -> None:
        self.assertFalse(is_green_lap(_s(10, is_inlap=True)))

    def test_excludes_pit(self) -> None:
        self.assertFalse(is_green_lap(_s(10, pit_this_lap=True)))

    def test_excludes_safety_car(self) -> None:
        self.assertFalse(is_green_lap(_s(12, had_safety_car=True)))


class TyreResetAndStintTests(unittest.TestCase):
    def test_wear_reset_requires_pit_and_large_negative_delta(self) -> None:
        self.assertTrue(
            is_wear_reset_plausible(_s(11, pit_this_lap=True, is_inlap=True, wear_delta_avg=-40.0))
        )
        self.assertFalse(is_wear_reset_plausible(_s(11, pit_this_lap=False, wear_delta_avg=-40.0)))
        self.assertFalse(is_wear_reset_plausible(_s(11, pit_this_lap=True, wear_delta_avg=1.5)))

    def test_singleton_pit_stint_not_race_stint(self) -> None:
        pit = _s(11, stint_id=2, lap_in_stint=1, pit_this_lap=True, is_inlap=True, lap_time_ms=95000)
        self.assertTrue(is_singleton_pit_stint([pit]))
        self.assertFalse(is_race_stint([pit]))

    def test_normal_stint_is_race_stint_even_on_first_lap(self) -> None:
        first = _s(1, stint_id=1, lap_in_stint=1, is_outlap=False, pit_this_lap=False)
        self.assertTrue(is_race_stint([first]))

    def test_state_marks_singleton_and_excludes_from_degradation(self) -> None:
        hist = [
            _s(10, stint_id=1, lap_in_stint=10),
            _s(11, stint_id=2, lap_in_stint=1, pit_this_lap=True, is_inlap=True, wear_delta_avg=-30.0),
            _s(12, stint_id=3, lap_in_stint=1, is_outlap=True, wear_delta_avg=2.0),
        ]
        pit_state = build_race_state(hist[1], hist)
        self.assertTrue(pit_state["data_quality"]["indicators"]["is_singleton_pit_stint"])
        self.assertFalse(pit_state["tyres"]["is_race_stint"])
        self.assertFalse(pit_state["tyres"]["usable_for_degradation"])
        self.assertTrue(pit_state["tyres"]["wear_reset_plausible"])
        out_state = build_race_state(hist[2], hist)
        self.assertFalse(out_state["pace"]["is_green_lap"])


class NullAndFuelTests(unittest.TestCase):
    def test_null_fuel_stays_null_and_is_not_imputed(self) -> None:
        row = _s(3, fuel_consumed_kg=None, fuel_at_end_kg=None, fuel_at_start_kg=None)
        state = build_race_state(row, [row])
        self.assertIsNone(state["fuel"]["fuel_consumed_kg"])
        self.assertIsNone(state["fuel"]["fuel_at_end_kg"])
        self.assertIsNone(state["fuel"]["recent_mean_consumed_kg"])
        self.assertEqual(state["fuel"]["recent_mean_n"], 0)

    def test_recent_fuel_mean_uses_green_laps_only_upto_l(self) -> None:
        hist = [
            _s(1, fuel_consumed_kg=1.0),
            _s(2, fuel_consumed_kg=9.9, pit_this_lap=True, is_inlap=True),
            _s(3, fuel_consumed_kg=1.2),
            _s(4, fuel_consumed_kg=1.4),
            _s(5, fuel_consumed_kg=1.6),
        ]
        mean_l3, n3 = recent_fuel_mean_kg(hist, 3, window=3)
        self.assertEqual(n3, 2)
        self.assertAlmostEqual(mean_l3, (1.0 + 1.2) / 2)
        mean_l5, n5 = recent_fuel_mean_kg(hist, 5, window=3)
        self.assertEqual(n5, 3)
        self.assertAlmostEqual(mean_l5, (1.2 + 1.4 + 1.6) / 3)
        mean_l4, _ = recent_fuel_mean_kg(hist, 4, window=3)
        self.assertNotAlmostEqual(mean_l4, mean_l5)

    def test_another_session_is_not_mixed_into_this_race(self) -> None:
        own = [_s(1, fuel_consumed_kg=1.0), _s(2, fuel_consumed_kg=1.4)]
        foreign = _s(2, session_uid=8, vehicle_idx=3, fuel_consumed_kg=40.0, lap_time_ms=50000)
        alone = build_race_state(own[1], own)
        mixed = build_race_state(own[1], [foreign, *own])
        self.assertEqual(mixed["session_uid"], "1")
        self.assertEqual(mixed["vehicle_idx"], 21)
        self.assertEqual(
            mixed["fuel"]["recent_mean_consumed_kg"],
            alone["fuel"]["recent_mean_consumed_kg"],
        )


class PaceNoFutureTests(unittest.TestCase):
    def test_pace_copied_from_current_row_ignores_later_times(self) -> None:
        hist = [
            _s(1, lap_time_ms=90000, rolling_mean_3_lap_ms=None),
            _s(2, lap_time_ms=88000, rolling_mean_3_lap_ms=None),
            _s(3, lap_time_ms=86000, rolling_mean_3_lap_ms=88000.0),
            _s(4, lap_time_ms=1, rolling_mean_3_lap_ms=999999.0),
        ]
        state = build_race_state(hist[2], hist)
        self.assertEqual(state["pace"]["lap_time_ms"], 86000)
        self.assertEqual(state["pace"]["rolling_mean_3_lap_ms"], 88000.0)
        self.assertNotEqual(state["pace"]["rolling_mean_3_lap_ms"], 999999.0)


class DataQualityTests(unittest.TestCase):
    def test_completeness_ratio_is_present_over_listed_fields(self) -> None:
        state = build_race_state(_s(5), [_s(5)])
        c = state["data_quality"]["completeness"]
        self.assertEqual(c["total"], 13)
        self.assertEqual(c["present"], 13)
        self.assertEqual(c["ratio"], 1.0)
        incomplete = _s(70, lap_time_ms=None, fuel_consumed_kg=None, fuel_at_end_kg=None)
        c2 = build_race_state(incomplete, [incomplete])["data_quality"]["completeness"]
        self.assertEqual(c2["present"], 10)
        self.assertAlmostEqual(c2["ratio"], 10 / 13)

    def test_indicators_for_sc_and_last_lap(self) -> None:
        sc = build_race_state(_s(12, had_safety_car=True), [_s(12, had_safety_car=True)])
        self.assertTrue(sc["data_quality"]["indicators"]["is_safety_car"])
        self.assertFalse(sc["data_quality"]["indicators"]["is_green_lap"])
        last = build_race_state(_s(70, lap_time_ms=None), [_s(70, lap_time_ms=None)])
        self.assertTrue(last["data_quality"]["indicators"]["is_last_lap"])
        self.assertFalse(last["taxonomy"]["PREDICTED"])


class DeterminismAndMultiSessionTests(unittest.TestCase):
    def test_json_is_stable(self) -> None:
        hist = [_s(i) for i in range(1, 6)]
        a = to_json(build_race_state(hist[4], hist))
        b = to_json(build_race_state(hist[4], hist))
        self.assertEqual(a, b)
        json.loads(a)

    def test_multiple_sessions_are_grouped(self) -> None:
        rows = [
            _s(1, session_uid=10),
            _s(1, session_uid=20),
            _s(2, session_uid=10),
        ]
        grouped = group_by_car(rows)
        self.assertEqual(len(grouped), 2)
        states = []
        for key in sorted(grouped):
            states.extend(build_race_states(grouped[key]))
        self.assertEqual(len(states), 3)
        self.assertEqual({s["session_uid"] for s in states}, {"10", "20"})


class IntegrationDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._skip_reason = None
        try:
            from telemetry.race_state import snapshots_from_db

            cls.snaps = snapshots_from_db()
            if not cls.snaps:
                cls._skip_reason = "no lap_feature rows"
        except Exception as exc:  # pragma: no cover
            cls._skip_reason = f"database not reachable: {exc}"
            cls.snaps = []

    def setUp(self) -> None:
        if self._skip_reason:
            self.skipTest(self._skip_reason)

    def test_montreal_lap_25_is_green_and_serialisable(self) -> None:
        montreal = [s for s in self.snaps if s.track == "Montreal"]
        states = build_race_states(montreal)
        s25 = next(s for s in states if s["lap"] == 25)
        self.assertEqual(s25["schema_version"], "race_state_v1")
        self.assertTrue(s25["pace"]["is_green_lap"])
        self.assertTrue(s25["tyres"]["is_race_stint"])
        self.assertFalse(s25["tyres"]["wear_reset_plausible"])
        self.assertIsNotNone(s25["pace"]["lap_time_ms"])
        self.assertIsNotNone(s25["fuel"]["recent_mean_consumed_kg"])
        json.loads(to_json(s25))

    def test_last_lap_has_null_time(self) -> None:
        montreal = [s for s in self.snaps if s.track == "Montreal"]
        last = build_race_states(montreal)[-1]
        self.assertIsNone(last["pace"]["lap_time_ms"])
        self.assertTrue(last["data_quality"]["indicators"]["is_last_lap"])
        self.assertFalse(last["pace"]["is_green_lap"])


if __name__ == "__main__":
    unittest.main()
