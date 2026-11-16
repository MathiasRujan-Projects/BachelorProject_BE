"""Build 2.1 Phase 5: plan_for_pit, unannounced stop, Monza 50% replay slice."""
from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.race_state import LapSnapshot  # noqa: E402
from telemetry.strategy_model import build_state, fit_prior, wear_level_end  # noqa: E402
from telemetry.strategy_sim import (  # noqa: E402
    COMPOUND_CHANGE_REQUIRED,
    PlanForPitState,
    build_new_plan_event,
    is_real_tyre_stop,
    plan_for_pit,
    plan_for_pit_state_from_sim,
    simulate,
)
from tests.test_strategy_model import _race  # noqa: E402
from tests.test_strategy_sim import _prior  # noqa: E402


def _corner_wear_lap(
    uid: int,
    lap: int,
    *,
    compound: int,
    age: int,
    stint: int,
    wear_end_corners: tuple[float, float, float, float],
    wear_rate: float = 3.0,
    pit: bool = False,
) -> LapSnapshot:
    worst = max(wear_end_corners)
    start = worst - wear_rate
    return LapSnapshot(
        session_uid=uid,
        vehicle_idx=21,
        lap_number=lap,
        track="Monza",
        lap_time_ms=79_000,
        compound_at_start=compound,
        tyre_age_at_start=age,
        fuel_at_start_kg=60.0,
        fuel_at_end_kg=58.5,
        fuel_consumed_kg=1.5,
        stint_id=stint,
        lap_in_stint=age + 1,
        wear_avg_start=start,
        wear_avg_end=worst,
        wear_delta_avg=wear_rate,
        wear_worst_start=start,
        wear_worst_end=worst,
        wear_delta_worst=wear_rate,
        pit_this_lap=pit,
        weather=0,
        track_temperature=35,
    )


def _monza_27_scenario() -> list[LapSnapshot]:
    """Synthetic Monza 27-lap 50%: C5 start, phantom pit counter lap 5, C3 6–19, stop lap 20 C4."""
    laps: list[LapSnapshot] = []
    for lap in range(1, 6):
        laps.append(
            _corner_wear_lap(
                90,
                lap,
                compound=16,
                age=lap - 1,
                stint=1,
                wear_end_corners=(30 + lap, 28 + lap, 27 + lap, 29 + lap),
                wear_rate=6.9,
            )
        )
    # Lap 5: phantom pit-stop counter would not split the stint (feature_builder rule).
    for lap in range(6, 20):
        age = lap - 6
        if lap == 16:
            corners = (48, 17, 43, 33)
        elif lap == 19:
            corners = (48, 17, 43, 33)
        else:
            corners = (8 + age, 7 + age, 7 + age, 8 + age)
        laps.append(
            _corner_wear_lap(
                90,
                lap,
                compound=18,
                age=age,
                stint=2,
                wear_end_corners=corners,
                wear_rate=3.2,
                pit=lap == 19,
            )
        )
    laps.append(
        _corner_wear_lap(
            90,
            20,
            compound=19,
            age=0,
            stint=3,
            wear_end_corners=(5, 5, 5, 5),
            wear_rate=2.0,
            pit=True,
        )
    )
    for lap in range(21, 28):
        laps.append(
            _corner_wear_lap(
                90,
                lap,
                compound=19,
                age=lap - 20,
                stint=3,
                wear_end_corners=(8, 8, 7, 8),
                wear_rate=2.0,
            )
        )
    return laps


class PlanForPitTests(unittest.TestCase):
    def test_next_lap_recommends_legal_compound(self) -> None:
        race = _race(9, "Z", n=30, slope_ms=40.0, wear_rate=0.4)
        prior = _prior(40.0)
        sim = simulate(race[10], race, prior, total_laps=30, session_type=15, track_id=11, weather=0)
        self.assertTrue(sim["available"])
        live = build_state(race[10], race, prior, total_laps=30, track_id=11, allow_provisional=True)
        assert live is not None
        pstate = plan_for_pit_state_from_sim(sim, live, prior)
        assert pstate is not None
        pit_lap = race[10].lap_number + 1
        out = plan_for_pit(pstate, pit_lap)
        self.assertTrue(out["available"])
        self.assertIsNotNone(out["recommended_compound"])
        self.assertIn("trace", out)
        self.assertIn("plan", out)

    def test_named_compound_is_costed(self) -> None:
        race = _race(9, "Z", n=30, slope_ms=0.0, wear_rate=0.3)
        prior = _prior(0.0)
        sim = simulate(race[8], race, prior, total_laps=30, session_type=15, track_id=11, weather=0)
        live = build_state(race[8], race, prior, total_laps=30, track_id=11, allow_provisional=True)
        assert live is not None
        pstate = plan_for_pit_state_from_sim(sim, live, prior)
        assert pstate is not None
        pit_lap = 12
        any_c = pstate.compounds[0]
        chosen = plan_for_pit(pstate, pit_lap, compound=any_c)
        self.assertTrue(chosen.get("available") or chosen.get("reason") == "no_legal_plan_at_pit_lap")


class UnannouncedStopTests(unittest.TestCase):
    def test_stop_detection_ignores_phantom_pit_counter(self) -> None:
        prev = LapSnapshot(1, 21, 4, compound_at_start=16, tyre_age_at_start=4)
        phantom = LapSnapshot(1, 21, 5, compound_at_start=16, tyre_age_at_start=5)
        self.assertFalse(is_real_tyre_stop(prev, phantom))

    def test_compound_change_is_a_stop(self) -> None:
        prev = LapSnapshot(1, 21, 19, compound_at_start=18, tyre_age_at_start=13)
        cur = LapSnapshot(1, 21, 20, compound_at_start=19, tyre_age_at_start=0)
        self.assertTrue(is_real_tyre_stop(prev, cur))

    def test_new_plan_event_after_stop(self) -> None:
        race = _race(9, "Z", n=30, pit_after=15)
        prior = _prior(30.0)
        cur = race[15]
        sim = simulate(cur, race, prior, total_laps=30, session_type=15, track_id=11, weather=0)
        from telemetry.strategy_sim import brief_strategy

        brief = brief_strategy(sim)
        prev = race[14]
        event = build_new_plan_event(
            lap_number=cur.lap_number,
            compound_at_start=cur.compound_at_start,
            strategy=brief,
            sim=sim,
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["compound"], cur.compound_at_start)


class MonzaReplaySlice(unittest.TestCase):
    def test_monza_27_matches_50pct_rule(self) -> None:
        race = _monza_27_scenario()
        prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))
        sim = simulate(
            race[17],
            race,
            prior,
            total_laps=27,
            session_type=15,
            track_id=11,
            weather=0,
            compounds=[16, 17, 18, 19, 20],
        )
        self.assertEqual(sim["compound_rule"], COMPOUND_CHANGE_REQUIRED)
        self.assertEqual(sim["compound_rule_source"], "standard_50%")
        used = set(sim.get("compounds_used") or [])
        self.assertGreaterEqual(len(used), 2)

    def test_provisional_plan_after_lap_20_stop_not_unavailable(self) -> None:
        race = _monza_27_scenario()
        prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))
        cur = race[19]  # lap index 19 = lap 20
        sim = simulate(cur, race, prior, total_laps=27, session_type=15, track_id=11, weather=0)
        self.assertTrue(sim["available"], msg=sim.get("reason"))
        self.assertTrue(sim.get("provisional"))

    def test_worst_corner_drives_wear_level(self) -> None:
        race = _monza_27_scenario()
        lap19 = race[18]
        self.assertAlmostEqual(wear_level_end(lap19) or 0.0, 48.0, places=1)

    def test_available_laps_are_legal_plans(self) -> None:
        from telemetry.phase5_build21_backtest import replay_metrics

        race = _monza_27_scenario()
        metrics = replay_metrics(race, total_laps=27, track_id=11)
        self.assertEqual(metrics["plan_legality_rate_available"], 1.0)
        self.assertEqual(metrics["not_available_laps"], 1)


if __name__ == "__main__":
    unittest.main()