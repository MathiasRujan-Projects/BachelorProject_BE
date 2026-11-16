"""Stint lap counts match between cost, wear, and describe_stints."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_RADIO_PLANNER", "rules")

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.phase5_monza_fixture import monza_27_scenario  # noqa: E402
from telemetry.prerace_strategy import describe_stints  # noqa: E402
from telemetry.strategy_model import fit_prior  # noqa: E402
from telemetry.strategy_sim import (  # noqa: E402
    build_state,
    enumerate_plans,
    plan_stint_lap_counts,
    stint_lap_count,
    COMPOUND_CHANGE_REQUIRED,
)


class StintLapCountTests(unittest.TestCase):
    def test_stint_laps_sum_to_remaining_race(self) -> None:
        race = monza_27_scenario()
        prior = fit_prior(race)
        L = 10
        state = build_state(race[L], race[: L + 1], prior, total_laps=27, track_id=11, allow_provisional=True)
        plans = enumerate_plans(
            state,
            prior,
            total_laps=27,
            current_compound=race[L].compound_at_start,
            used_compounds={16},
            compounds=[16, 17, 18],
            compound_rule=COMPOUND_CHANGE_REQUIRED,
        )
        self.assertTrue(plans)
        for plan in plans[:20]:
            counts = plan_stint_lap_counts(L, 27, plan.stops)
            self.assertEqual(sum(counts), 27 - L)
            described = describe_stints(L, 27, race[L].compound_at_start, plan.stops)
            self.assertEqual([s["laps"] for s in described], counts)

    def test_wear_uses_same_lap_count_as_cost(self) -> None:
        """new_stint_cost n equals stint_lap_count for the same segment."""
        from telemetry.strategy_sim import StintModel, new_stint_cost

        model = StintModel(16, 80000.0, 80.0, 6.0)
        for completed, pit in [(10, 17), (10, 27), (17, 22)]:
            n = stint_lap_count(completed, pit)
            _laps, wear, _cliff = new_stint_cost(model, n, 0.0)
            self.assertAlmostEqual(wear, n * 6.0, places=3)


if __name__ == "__main__":
    unittest.main()