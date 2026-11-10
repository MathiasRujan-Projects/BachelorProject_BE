"""Rejoin range after a stop under a safety car / VSC, from the live gaps of every car."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.live_race_engineer import LiveOrchestrator, MemoryProgress  # noqa: E402
from telemetry.sc_strategy import BOX, brief_decision, decision_line  # noqa: E402
from telemetry.track_position import Car, cars_from_progress, estimate_rejoin, rejoin_line  # noqa: E402
from tests.test_sc_strategy import decide, forced_stop_race  # noqa: E402


def row(index: int, position: int, gap_ms: int, pit: int = 0, status: int = 2) -> dict:
    return {
        "index": index,
        "position": position,
        "delta_to_leader_ms": gap_ms,
        "pit_status": pit,
        "result_status": status,
    }


def field(gaps_s: list[float], pit_positions: tuple[int, ...] = ()) -> list[Car]:
    """Cars P1.. with these gaps to the leader (index = position - 1)."""
    return [Car(i, i + 1, g, (i + 1) in pit_positions) for i, g in enumerate(gaps_s)]


class CarsTests(unittest.TestCase):
    def test_active_cars_with_gaps_only(self) -> None:
        cars = cars_from_progress(
            [
                row(0, 1, 0),
                row(1, 2, 2500, pit=1),
                row(2, 3, 4000, status=4),  # retired
                row(3, 0, 5000),  # no position yet
                {"index": 4, "position": 5, "delta_to_leader_ms": None, "result_status": 2},
                "junk",
            ]
        )
        self.assertEqual([(c.index, c.position, c.gap_s, c.in_pit) for c in cars], [(0, 1, 0.0, False), (1, 2, 2.5, True)])

    def test_empty_input(self) -> None:
        self.assertEqual(cars_from_progress(None), [])


class RejoinTests(unittest.TestCase):
    def test_vsc_keeps_the_gaps(self) -> None:
        cars = field([0.0, 3.0, 5.0, 9.0, 20.0, 40.0])  # the player is P2
        r = estimate_rejoin(cars, 1, 8.0, period="vsc")
        self.assertEqual((r["lost_worst"], r["lost_closed"]), (2, 2))  # P3 (+2 s) and P4 (+6 s) are within 8 s
        self.assertEqual((r["rejoin_worst"], r["rejoin_closed"]), (4, 4))
        self.assertEqual(r["lost_expected"], 1)  # 2 cars x (1 - 0.45), rounded
        self.assertEqual(r["rejoin_expected"], 3)

    def test_safety_car_bunches_the_field(self) -> None:
        cars = field([0.0, 3.0, 5.0, 9.0, 20.0, 40.0])
        r = estimate_rejoin(cars, 1, 8.0, period="sc", spacing_s=0.4)
        self.assertEqual(r["lost_worst"], 2)
        self.assertEqual(r["lost_closed"], 4)  # 4 cars behind, 8 s / 0.4 s would pass 20: all of them
        self.assertEqual(r["rejoin_closed"], 6)

    def test_closed_is_limited_by_what_the_cost_can_pass(self) -> None:
        cars = field([0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
        r = estimate_rejoin(cars, 0, 1.0, period="sc", spacing_s=0.4)
        self.assertEqual(r["lost_closed"], 2)  # 1.0 / 0.4 = 2 cars

    def test_cars_in_the_pit_lane_are_not_counted(self) -> None:
        cars = field([0.0, 2.0, 4.0, 6.0], pit_positions=(3,))
        r = estimate_rejoin(cars, 0, 10.0, period="vsc")
        self.assertEqual(r["lost_worst"], 2)
        self.assertEqual(r["cars_in_pit"], 1)

    def test_many_cars_already_in_the_pit_lane_raise_the_share(self) -> None:
        cars = field([0.0, 1.0, 2.0, 3.0, 4.0, 5.0], pit_positions=(2, 3, 4, 5))
        r = estimate_rejoin(cars, 0, 10.0, period="vsc")
        self.assertEqual(r["others_pit_share"], 0.8)
        self.assertEqual((r["lost_worst"], r["lost_expected"]), (1, 0))  # only P6 is free to pass

    def test_the_share_can_be_given(self) -> None:
        cars = field([0.0, 1.0, 2.0, 3.0, 4.0])
        self.assertEqual(estimate_rejoin(cars, 0, 10.0, period="vsc", others_pit_share=0.0)["lost_expected"], 4)
        self.assertEqual(estimate_rejoin(cars, 0, 10.0, period="vsc", others_pit_share=1.0)["lost_expected"], 0)

    def test_leader_with_a_big_gap_loses_nothing_at_vsc(self) -> None:
        r = estimate_rejoin(field([0.0, 30.0, 45.0]), 0, 11.0, period="vsc")
        self.assertEqual(r["lost_worst"], 0)
        self.assertEqual(r["rejoin_worst"], 1)

    def test_last_car_cannot_lose_places(self) -> None:
        r = estimate_rejoin(field([0.0, 5.0, 10.0]), 2, 11.0, period="sc")
        self.assertEqual((r["lost_worst"], r["lost_closed"]), (0, 0))

    def test_without_the_player_or_cost(self) -> None:
        self.assertIsNone(estimate_rejoin(field([0.0, 1.0]), 7, 5.0, period="sc"))
        self.assertIsNone(estimate_rejoin(field([0.0, 1.0]), 0, float("nan"), period="sc"))
        self.assertIsNone(estimate_rejoin(field([0.0, 1.0]), 0, -1.0, period="sc"))


class LineTests(unittest.TestCase):
    def test_range_and_single_value(self) -> None:
        self.assertEqual(rejoin_line({"rejoin_expected": 4, "rejoin_worst": 9}), "Rejoin P4, worst P9.")
        self.assertEqual(rejoin_line({"rejoin_expected": 5, "rejoin_worst": 5}), "Rejoin P5.")
        self.assertEqual(rejoin_line({"rejoin_expected": 1, "rejoin_worst": 1}), "Rejoin P1.")
        self.assertIsNone(rejoin_line(None))
        self.assertIsNone(rejoin_line({}))


class DecisionTests(unittest.TestCase):
    def test_without_the_field_the_call_is_unchanged(self) -> None:
        d = decide(*forced_stop_race())
        self.assertIsNone(d["positions"])
        self.assertEqual(decision_line(d), f"Box, box. {d['compound']}.")

    def test_with_the_field_the_range_follows_the_call(self) -> None:
        cars = field([0.0, 3.0, 5.0, 9.0, 20.0, 40.0])
        d = decide(*forced_stop_race(), cars=cars, player_index=1)
        self.assertEqual(d["action"], BOX)
        self.assertEqual(d["positions"]["position_now"], 2)
        self.assertTrue(decision_line(d).startswith(f"Box, box. {d['compound']}. Rejoin P"))
        self.assertTrue(any("nobody else stops" in item for item in d["limits"]))
        self.assertEqual(brief_decision(d)["positions"], d["positions"])

    def test_stop_cost_comes_from_the_central_factor(self) -> None:
        cars = field([0.0, 3.0, 5.0])
        d = decide(*forced_stop_race(), cars=cars, player_index=0)
        central = next(s for s in d["scenarios"] if s["name"] == "central")
        self.assertEqual(d["positions"]["stop_cost_s"], central["stop_cost_s"])

    def test_unknown_player_gives_no_range(self) -> None:
        d = decide(*forced_stop_race(), cars=field([0.0, 3.0]), player_index=9)
        self.assertIsNone(d["positions"])


class OrchestratorFieldTests(unittest.TestCase):
    def make(self) -> LiveOrchestrator:
        return LiveOrchestrator(source=object(), progress=MemoryProgress(), emit=False)

    def test_update_field_reads_the_live_snapshot(self) -> None:
        orch = self.make()
        orch.update_field({"player_car_index": 3, "cars_progress": [row(3, 1, 0), row(4, 2, 1500)]})
        self.assertEqual(orch.field_player, 3)
        self.assertEqual([c.index for c in orch.field_cars], [3, 4])

    def test_update_field_never_raises(self) -> None:
        orch = self.make()
        orch.update_field({"player_car_index": "x", "cars_progress": [row(3, 1, 0)]})
        self.assertIsNone(orch.field_cars)
        orch.update_field(None)


if __name__ == "__main__":
    unittest.main()
