"""Race-start laps: detection from lights-out events and exclusion from pace / degradation fits."""
from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.race_state import (  # noqa: E402
    LapSnapshot,
    get_race_start_rule,
    is_start_affected,
    mark_standing_starts,
    race_start_rule,
    set_race_start_rule,
    start_lap_source,
)
from telemetry.strategy_model import (  # noqa: E402
    FUEL_EFFECT_MS_PER_KG,
    build_state,
    clean_stint_laps,
    fit_prior,
)

BURN_KG = 1.5
LAP_S = 90.0


def _race(
    uid: int = 1,
    n: int = 30,
    *,
    slope_ms: float = 60.0,
    start_loss_ms: float = 2400.0,
    pit_after: int | None = 16,
    sc_laps: tuple[int, ...] = (),
    compound: int = 17,
) -> list[LapSnapshot]:
    """Fuel-corrected time = 80 s + slope * age; race lap 1 is slow by ``start_loss_ms`` (standing start)."""
    laps: list[LapSnapshot] = []
    stint, age = 1, 0
    for i in range(1, n + 1):
        pit = pit_after is not None and i == pit_after
        fuel_start = 100.0 - BURN_KG * (i - 1)
        fuel_mid = fuel_start - BURN_KG / 2
        t = 80_000.0 + FUEL_EFFECT_MS_PER_KG * fuel_mid + slope_ms * age + (start_loss_ms if i == 1 else 0.0)
        laps.append(
            LapSnapshot(
                session_uid=uid,
                vehicle_idx=21,
                lap_number=i,
                track="T",
                lap_time_ms=int(round(t)),
                is_outlap=pit_after is not None and i == pit_after + 1,
                is_inlap=pit,
                compound_at_start=compound,
                tyre_age_at_start=age,
                fuel_at_start_kg=fuel_start,
                fuel_at_end_kg=fuel_start - BURN_KG,
                fuel_consumed_kg=BURN_KG,
                stint_id=stint,
                lap_in_stint=age + 1,
                wear_avg_start=1.5 * age,
                wear_avg_end=1.5 * (age + 1),
                wear_delta_avg=1.5,
                pit_this_lap=pit,
                had_safety_car=i in sc_laps,
                track_temperature=35,
            )
        )
        age += 1
        if pit:
            stint, age = stint + 1, 0
    return laps


def _lap_end_times(laps: list[LapSnapshot]) -> dict[tuple[int, int, int], float]:
    return {(s.session_uid, s.vehicle_idx, s.lap_number): LAP_S * s.lap_number for s in laps}


class DetectionTests(unittest.TestCase):
    def test_lights_out_at_session_start_marks_lap_one(self) -> None:
        laps = _race()
        marked = mark_standing_starts(laps, {1: [0.0]}, _lap_end_times(laps))
        self.assertEqual([s.lap_number for s in marked if s.standing_start], [1])
        self.assertTrue(all(s.standing_start is False for s in marked if s.lap_number > 1))
        self.assertEqual(start_lap_source(marked[0]), "event")

    def test_standing_restart_marks_the_lap_in_progress(self) -> None:
        laps = _race()
        # Red-flag restart during lap 14 (Spa F1 26: lights out at 1947 s, lap 14).
        marked = mark_standing_starts(laps, {1: [0.0, LAP_S * 13 + 5.0]}, _lap_end_times(laps))
        self.assertEqual([s.lap_number for s in marked if s.standing_start], [1, 14])

    def test_no_event_stored_falls_back_to_race_lap_one_with_a_label(self) -> None:
        laps = mark_standing_starts(_race(), {}, {})
        self.assertIsNone(laps[0].standing_start)
        self.assertEqual(start_lap_source(laps[0]), "lap1_fallback")
        self.assertIsNone(start_lap_source(laps[1]))

    def test_other_sessions_are_untouched(self) -> None:
        laps = _race(uid=2)
        self.assertTrue(all(s.standing_start is None for s in mark_standing_starts(laps, {1: [0.0]}, _lap_end_times(laps))))


class RuleTests(unittest.TestCase):
    def setUp(self) -> None:
        laps = _race(sc_laps=(8, 9))
        self.laps = mark_standing_starts(laps, {1: [0.0]}, _lap_end_times(laps))

    def tearDown(self) -> None:
        set_race_start_rule("off")

    def _excluded(self, rule: str) -> list[int]:
        with race_start_rule(rule):
            return [s.lap_number for s in self.laps if is_start_affected(s, self.laps)]

    def test_off_is_the_deployed_default_and_excludes_nothing(self) -> None:
        self.assertEqual(get_race_start_rule(), "off")
        self.assertEqual(self._excluded("off"), [])

    def test_standing_start_excludes_only_the_start_lap(self) -> None:
        self.assertEqual(self._excluded("standing_start"), [1])

    def test_restart_after_safety_car_and_laps_after_a_stop_are_kept(self) -> None:
        kept = set(range(1, 31)) - set(self._excluded("standing_start"))
        self.assertIn(10, kept)  # first green lap after the SC (laps 8-9)
        self.assertIn(18, kept)  # second lap of the new stint (out-lap 17)
        self.assertIn(2, kept)  # race lap 2 is a tyre sample

    def test_first_two_laps_sensitivity_rule(self) -> None:
        self.assertEqual(self._excluded("first_two_laps"), [1, 2])
        restarted = [replace(s, standing_start=s.lap_number in (1, 14)) for s in self.laps]
        with race_start_rule("first_two_laps"):
            out = [s.lap_number for s in restarted if is_start_affected(s, restarted)]
        self.assertEqual(out, [1, 2, 14, 15])

    def test_context_manager_restores_and_unknown_rule_raises(self) -> None:
        with race_start_rule("standing_start"):
            self.assertEqual(get_race_start_rule(), "standing_start")
        self.assertEqual(get_race_start_rule(), "off")
        with self.assertRaises(ValueError):
            set_race_start_rule("drop_everything")

    def test_clean_laps_follow_the_rule(self) -> None:
        last = self.laps[14]
        with race_start_rule("off"):
            self.assertIn(1, [s.lap_number for s in clean_stint_laps(self.laps, last)])
        with race_start_rule("standing_start"):
            self.assertNotIn(1, [s.lap_number for s in clean_stint_laps(self.laps, last)])


class MonzaRegressionTests(unittest.TestCase):
    """Monza F1 26: a standing-start lap 2.4 s slow (inside the 2.5 s clean-lap margin) turned a
    60 ms/lap stint into an apparent -19 ms/lap one, so the engineer and the judge both saw tyres
    that got faster with age."""

    def tearDown(self) -> None:
        set_race_start_rule("off")

    def test_start_lap_no_longer_bends_the_observed_slope(self) -> None:
        prior = fit_prior(_race(uid=7, start_loss_ms=0.0) + _race(uid=8, start_loss_ms=0.0) + _race(uid=9, start_loss_ms=0.0)
                          + _race(uid=10, start_loss_ms=0.0))
        laps = _race()
        laps = mark_standing_starts(laps, {1: [0.0]}, _lap_end_times(laps))
        current = laps[12]  # end of lap 13
        with race_start_rule("off"):
            off = build_state(current, laps, prior)
        with race_start_rule("standing_start"):
            fixed = build_state(current, laps, prior)
        assert off is not None and fixed is not None
        self.assertLess(off.slope_observed_ms, 0.0)
        self.assertAlmostEqual(fixed.slope_observed_ms, 60.0, delta=1.0)
        self.assertEqual(fixed.n_slope_laps, off.n_slope_laps - 1)

    def test_stints_without_a_start_lap_are_unchanged(self) -> None:
        prior = fit_prior(_race(uid=7) + _race(uid=8) + _race(uid=9) + _race(uid=10))
        laps = _race()
        laps = mark_standing_starts(laps, {1: [0.0]}, _lap_end_times(laps))
        current = laps[25]  # second stint
        with race_start_rule("off"):
            off = build_state(current, laps, prior)
        with race_start_rule("standing_start"):
            fixed = build_state(current, laps, prior)
        assert off is not None and fixed is not None
        self.assertAlmostEqual(off.slope_observed_ms, fixed.slope_observed_ms, places=6)
        self.assertAlmostEqual(off.anchor_ms, fixed.anchor_ms, places=6)


if __name__ == "__main__":
    unittest.main()
