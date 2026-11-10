"""PHASE 5 strategy simulator: plan costs, compound rule, damage, stint limits, leakage."""
from __future__ import annotations

import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.strategy_model import (  # noqa: E402
    FUEL_EFFECT_MS_PER_KG,
    build_state,
    fit_prior,
    fuel_mid_ahead,
    predicted_lap_ms,
)
from telemetry.track_position import Car  # noqa: E402
from telemetry.strategy_sim import (  # noqa: E402
    DAMAGE_PACE_MS_PER_PCT,
    MIN_STINT_LAPS,
    Damage,
    DamageCost,
    LapWing,
    brief_strategy,
    current_stint_cost,
    fit_damage_cost,
    simulate,
)
from tests.test_strategy_model import _race  # noqa: E402

TOTAL = 40


def _prior(slope_ms: float = 60.0):
    return fit_prior(
        _race(1, "A", slope_ms=slope_ms) + _race(2, "B", slope_ms=slope_ms) + _race(3, "C", slope_ms=slope_ms)
    )


class CostTests(unittest.TestCase):
    def test_closed_form_matches_lap_by_lap(self) -> None:
        test = _race(9, "Z")
        state = build_state(test[14], test, _prior())
        laps, _wear, _cliff = current_stint_cost(state, 12)
        fuel = sum(FUEL_EFFECT_MS_PER_KG * fuel_mid_ahead(state, j) for j in range(1, 13))
        self.assertAlmostEqual(laps + fuel, sum(predicted_lap_ms(state, j) for j in range(1, 13)), places=3)


class RuleTests(unittest.TestCase):
    def test_two_compound_rule_forces_a_stop(self) -> None:
        test = _race(9, "Z", slope_ms=0.0, wear_rate=0.5)
        r = simulate(test[14], test, _prior(0.0), total_laps=TOTAL)
        self.assertTrue(r["available"])
        self.assertEqual(r["best"]["n_stops"], 1)
        self.assertNotEqual(r["best"]["stops"][0]["compound"], test[14].compound_at_start)

    def test_no_stop_when_rule_already_met_and_no_degradation(self) -> None:
        test = _race(9, "Z", slope_ms=0.0, wear_rate=0.5, pit_after=10)
        test = [s if s.lap_number <= 10 else replace(s, compound_at_start=17) for s in test]
        r = simulate(test[20], test, _prior(0.0), total_laps=TOTAL)
        self.assertEqual(r["best"]["n_stops"], 0)
        self.assertGreater(r["margin_to_next_ms"], 0)

    def test_new_stints_respect_minimum_length(self) -> None:
        test = _race(9, "Z", slope_ms=400.0)
        r = simulate(test[14], test, _prior(400.0), total_laps=TOTAL)
        for plan in [r["best"], *r["alternatives"]]:
            laps = [s["lap"] for s in plan["stops"]] + [TOTAL]
            for a, b in zip(laps, laps[1:]):
                self.assertGreaterEqual(b - a, MIN_STINT_LAPS)


class StrategyTests(unittest.TestCase):
    def test_heavier_degradation_means_more_stops(self) -> None:
        light = _race(9, "Z", slope_ms=20.0)
        heavy = _race(9, "Z", slope_ms=600.0)
        r_light = simulate(light[5], light, _prior(20.0), total_laps=TOTAL)
        r_heavy = simulate(heavy[5], heavy, _prior(600.0), total_laps=TOTAL)
        self.assertGreater(r_heavy["best"]["n_stops"], r_light["best"]["n_stops"])

    def test_broken_wing_boxes_this_lap(self) -> None:
        test = _race(9, "Z", slope_ms=40.0)
        prior = _prior(40.0)
        clean = simulate(test[9], test, prior, total_laps=TOTAL)
        self.assertFalse(clean["box_this_lap"])
        broken = simulate(test[9], test, prior, total_laps=TOTAL, damage=Damage(front_wing_pct=50.0))
        self.assertTrue(broken["box_this_lap"])
        self.assertEqual(broken["best"]["stops"][0]["lap"], 11)
        self.assertLess(broken["box_now_vs_stay_ms"], 0)
        self.assertIsNotNone(broken["best_if_stay_out"])
        json.dumps(broken)


class DamageTests(unittest.TestCase):
    def test_damage_already_in_pace_is_not_charged_twice(self) -> None:
        d = Damage(front_wing_pct=40.0, anchor_front_wing_pct=40.0, ms_per_pct=25.0)
        self.assertEqual(d.lap_delta_ms(repaired=False), 0.0)
        self.assertEqual(d.lap_delta_ms(repaired=True), -1000.0)

    def test_anchor_damage_comes_from_wing_by_lap(self) -> None:
        test = _race(9, "Z", slope_ms=40.0)
        wing = {lap: (40.0 if lap >= 5 else 0.0) for lap in range(1, TOTAL + 1)}
        r = simulate(test[9], test, _prior(40.0), total_laps=TOTAL, wing_by_lap=wing)
        self.assertEqual(r["damage"]["front_wing_pct"], 40.0)
        self.assertEqual(r["damage"]["anchor_front_wing_pct"], 40.0)
        self.assertEqual(r["damage"]["unrepaired_ms_per_lap"], 0.0)
        self.assertTrue(r["best"]["repair_front_wing"])

    def test_small_damage_is_not_worth_a_wing_change(self) -> None:
        test = _race(9, "Z", slope_ms=40.0)
        r = simulate(test[9], test, _prior(40.0), total_laps=TOTAL, damage=Damage(front_wing_pct=2.0))
        self.assertFalse(r["best"]["repair_front_wing"])
        self.assertIn("damage_not_repaired", r["best"]["flags"])

    def test_fit_recovers_known_wing_cost(self) -> None:
        beta = 30.0
        snaps, wing = [], {}
        for uid, hit in ((1, 15), (2, 22), (3, 10)):
            race = _race(uid, "A", slope_ms=50.0, jitter_ms=150.0)
            for s in race:
                pct = 40.0 if s.lap_number >= hit else 0.0
                wing[(uid, 21, s.lap_number)] = LapWing(pct, pct)
                snaps.append(replace(s, lap_time_ms=int(s.lap_time_ms + beta * pct)))
        cost = fit_damage_cost(snaps, wing)
        self.assertEqual(cost.source, "fitted")
        self.assertTrue(cost.significant)
        self.assertEqual(cost.n_identifying_stints, 3)
        self.assertAlmostEqual(cost.ms_per_pct, beta, delta=2.0)

    def test_insignificant_fit_uses_the_assumption(self) -> None:
        weak = DamageCost(-13.4, 19.8, 771, 149, 5, "fitted")
        strong = DamageCost(30.0, 5.0, 771, 149, 5, "fitted")
        self.assertEqual(weak.effective_ms_per_pct(), DAMAGE_PACE_MS_PER_PCT)
        self.assertEqual(strong.effective_ms_per_pct(), 30.0)

    def test_no_damage_variation_falls_back_to_assumption(self) -> None:
        race = _race(1, "A")
        wing = {(1, 21, s.lap_number): LapWing(0.0, 0.0) for s in race}
        self.assertEqual(fit_damage_cost(race, wing).source, "assumed")


class EarlyStintAndRejoinTests(unittest.TestCase):
    def test_early_stint_withholds_box_unless_mandatory(self) -> None:
        test = _race(9, "Z", slope_ms=40.0)
        r = simulate(test[2], test, _prior(40.0), total_laps=TOTAL, damage=Damage(front_wing_pct=50.0))
        self.assertFalse(r["box_this_lap"])
        if r.get("cheapest_is_box_now"):
            self.assertEqual(r["pit_window"]["reason"], "early_stint")
        later = simulate(test[9], test, _prior(40.0), total_laps=TOTAL, damage=Damage(front_wing_pct=50.0))
        self.assertTrue(later["box_this_lap"])

    def test_green_rejoin_is_reported_not_priced(self) -> None:
        test = _race(9, "Z", slope_ms=40.0)
        prior = _prior(40.0)
        cars = [Car(0, 1, 0.0, False), Car(1, 2, 2.0, False), Car(21, 3, 5.0, False), Car(2, 4, 25.0, False)]
        plain = simulate(test[14], test, prior, total_laps=TOTAL)
        with_field = simulate(
            test[14],
            test,
            prior,
            total_laps=TOTAL,
            cars=cars,
            player_index=21,
            pit_loss={"pit_loss_ms": 18000.0, "source": "pit_loss_v1", "reliability": "high", "n_stops": 4},
        )
        self.assertEqual(plain["best"]["total_ms"], with_field["best"]["total_ms"])
        self.assertEqual(with_field["rejoin"]["position_now"], 3)
        self.assertEqual(brief_strategy(with_field)["rejoin"]["position_now"], 3)


class LeakageTests(unittest.TestCase):
    def test_future_laps_do_not_change_plan(self) -> None:
        prior = _prior()
        test = _race(9, "Z")
        mutated = test[:15] + _race(9, "Z", slope_ms=999.0, pit_after=20)[15:]
        self.assertEqual(
            simulate(test[14], test, prior, total_laps=TOTAL),
            simulate(test[14], mutated, prior, total_laps=TOTAL),
        )


if __name__ == "__main__":
    unittest.main()
