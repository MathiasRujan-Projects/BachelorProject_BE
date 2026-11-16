"""Race-distance compound obligation. Does not write to PostgreSQL."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.strategy_sim import (  # noqa: E402
    COMPOUND_CHANGE_NOT_REQUIRED,
    COMPOUND_CHANGE_REQUIRED,
    COMPOUND_RULE_UNKNOWN,
    Damage,
    resolve_compound_rule,
    simulate,
)
from tests.test_strategy_model import _race  # noqa: E402
from tests.test_strategy_sim import _prior  # noqa: E402


def _at(total: int, lap: int, **kwargs):
    race = _race(9, "Mexico", n=total, slope_ms=0.0, wear_rate=0.2, compound=16)
    return simulate(race[lap - 1], race, _prior(0.0), total_laps=total, **kwargs)


class CompoundRuleTests(unittest.TestCase):
    def test_standard_five_lap_dry_race_allows_no_stop(self) -> None:
        r = _at(5, 2, session_type=15, track_id=19, weather=0)
        self.assertEqual(r["compound_rule"], COMPOUND_CHANGE_NOT_REQUIRED)
        self.assertEqual(r["compound_rule_source"], "standard_five_lap_race")
        self.assertEqual(r["best"]["n_stops"], 0)
        self.assertFalse(r["pit_window"]["mandatory_stop"])
        self.assertEqual(r["min_stint_role"], "planner_heuristic")

    def test_five_lap_repair_can_still_box_without_becoming_mandatory(self) -> None:
        r = _at(
            5, 2,
            session_type=15, track_id=19, weather=0,
            damage=Damage(front_wing_pct=80.0, ms_per_pct=200.0),
        )
        self.assertEqual(r["compound_rule"], COMPOUND_CHANGE_NOT_REQUIRED)
        self.assertFalse(r["pit_window"]["mandatory_stop"])
        self.assertTrue(r["box_this_lap"])
        self.assertEqual(r["best"]["stops"][0]["lap"], 3)
        self.assertTrue(r["best"]["repair_front_wing"])

    def test_five_lap_does_not_pit_on_the_final_lap(self) -> None:
        r = _at(
            5, 4,
            session_type=15, track_id=19, weather=0,
            damage=Damage(front_wing_pct=80.0, ms_per_pct=200.0),
        )
        self.assertFalse(r["box_this_lap"])
        self.assertTrue(all(s["lap"] < 5 for s in r["best"]["stops"]))

    def test_standard_distance_presets_keep_the_compound_stop(self) -> None:
        for laps, source in ((18, "standard_25%"), (25, "standard_35%"), (36, "standard_50%"), (71, "standard_100%")):
            r = _at(laps, 6, session_type=15, track_id=19, weather=0)
            self.assertEqual(r["compound_rule"], COMPOUND_CHANGE_REQUIRED, laps)
            self.assertEqual(r["compound_rule_source"], source, laps)
            self.assertGreaterEqual(r["best"]["n_stops"], 1, laps)
            self.assertNotEqual(r["best"]["stops"][0]["compound"], 16, laps)
            self.assertTrue(all(1 < s["lap"] < laps for s in r["best"]["stops"]))

    def test_wet_full_distance_does_not_require_two_drys(self) -> None:
        r = _at(71, 6, session_type=15, track_id=19, weather=4)
        self.assertEqual(r["compound_rule"], COMPOUND_CHANGE_NOT_REQUIRED)
        self.assertEqual(r["compound_rule_source"], "wet_or_intermediate")
        self.assertEqual(r["best"]["n_stops"], 0)

    def test_intermediate_compound_is_the_same_exception(self) -> None:
        race = _race(9, "Mexico", n=71, slope_ms=0.0, wear_rate=0.2, compound=7)
        r = simulate(race[5], race, _prior(0.0), total_laps=71, session_type=15, track_id=19, weather=0)
        self.assertEqual(r["compound_rule_source"], "wet_or_intermediate")
        self.assertEqual(r["best"]["n_stops"], 0)

    def test_override_can_require_a_stop_on_five_laps(self) -> None:
        r = _at(5, 2, session_type=15, track_id=19, weather=0, compound_rule=COMPOUND_CHANGE_REQUIRED)
        self.assertEqual(r["compound_rule_source"], "override")
        self.assertGreaterEqual(r["best"]["n_stops"], 1)

    def test_unrecognised_distance_defaults_required_on_race_sessions(self) -> None:
        r = _at(12, 3, session_type=15, track_id=19, weather=0)
        self.assertEqual(r["compound_rule"], COMPOUND_CHANGE_REQUIRED)
        self.assertEqual(r["compound_rule_source"], "unrecognised_distance_race_default")

    def test_monza_27_matches_fifty_percent_band(self) -> None:
        rule = resolve_compound_rule(total_laps=27, session_type=15, track_id=11, weather=0)
        self.assertEqual(rule["status"], COMPOUND_CHANGE_REQUIRED)
        self.assertEqual(rule["source"], "standard_50%")
        r = _at(27, 8, session_type=15, track_id=11, weather=0, compounds=[16, 17, 18, 19, 20])
        self.assertGreaterEqual(r["best"]["n_stops"], 1)

    def test_omitted_session_keeps_the_historical_rule(self) -> None:
        rule = resolve_compound_rule(total_laps=40)
        self.assertEqual(rule["status"], COMPOUND_CHANGE_REQUIRED)
        self.assertEqual(rule["source"], "legacy_unspecified")
        self.assertEqual(rule["min_stint_laps"], 3)

    def test_practice_does_not_inherit_the_race_obligation(self) -> None:
        rule = resolve_compound_rule(total_laps=71, session_type=1, track_id=19, weather=0)
        self.assertEqual(rule["status"], COMPOUND_CHANGE_NOT_REQUIRED)
        self.assertEqual(rule["source"], "not_a_race_session")
