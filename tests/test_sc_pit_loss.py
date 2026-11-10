"""Pit cost under green / SC in the recorded races: periods from the conditions and stops of other cars."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.real_pit_cost import GREEN, SC, VSC  # noqa: E402
from telemetry.sc_pit_loss import periods_from_conditions, stops_from_opponent_laps  # noqa: E402

LAP_S = 100.0


class PeriodsTests(unittest.TestCase):
    def test_sc_and_vsc_runs(self) -> None:
        rows = [(0.0, 0), (100.0, 1), (200.0, 0), (300.0, 2), (330.0, 0), (400.0, 0)]
        self.assertEqual(periods_from_conditions(rows), [(100.0, 200.0, SC), (300.0, 330.0, VSC)])

    def test_flicker_is_dropped(self) -> None:
        self.assertEqual(periods_from_conditions([(0.0, 0), (50.0, 2), (51.0, 0), (60.0, 0)]), [])

    def test_open_period_ends_at_the_last_sample(self) -> None:
        self.assertEqual(periods_from_conditions([(0.0, 0), (50.0, 1), (90.0, 1)]), [(50.0, 90.0, SC)])

    def test_formation_is_not_a_period(self) -> None:
        self.assertEqual(periods_from_conditions([(0.0, 3), (30.0, 0), (60.0, 0)]), [])


def _lap(car: int, lap: int, time_s: float | None = LAP_S, pitted: int = 0, stops: int = 0) -> dict:
    return {
        "vehicle_idx": car,
        "lap_number": lap,
        "lap_time_ms": None if time_s is None else int(time_s * 1000),
        "pitted": pitted,
        "num_pit_stops_end": stops,
        "session_time_end": lap * LAP_S,
    }


def _field(pit_car_extra: float = 18.0) -> list[dict]:
    """Ten cars at 100 s laps. Car 99 pits: lap 5 is the in-lap (+3 s), lap 6 carries the rest."""
    laps = [_lap(c, n) for c in range(10) for n in range(1, 11)]
    for n in range(1, 11):
        if n == 5:
            laps.append(_lap(99, n, LAP_S + 3.0, pitted=1, stops=0))
        elif n == 6:
            laps.append(_lap(99, n, LAP_S + pit_car_extra - 3.0, pitted=1, stops=1))
        else:
            laps.append(_lap(99, n, stops=1 if n > 6 else 0))
    return laps


class StopsTests(unittest.TestCase):
    def test_green_stop_cost_is_the_time_lost_over_the_field(self) -> None:
        stops = stops_from_opponent_laps(_field(), [], circuit="X", session_uid=1)
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["period"], GREEN)
        self.assertAlmostEqual(stops[0]["cost_s"], 18.0)

    def test_stop_inside_an_sc_period(self) -> None:
        stops = stops_from_opponent_laps(_field(10.0), [(350.0, 700.0, SC)], circuit="X", session_uid=1)
        self.assertEqual(stops[0]["period"], SC)
        self.assertEqual(stops[0]["lap_share"], 1.0)
        self.assertAlmostEqual(stops[0]["cost_s"], 10.0)

    def test_sc_covering_part_of_the_stop_keeps_the_share(self) -> None:
        stops = stops_from_opponent_laps(_field(), [(450.0, 700.0, SC)], circuit="X", session_uid=1)
        self.assertEqual(stops[0]["period"], SC)
        self.assertLess(stops[0]["lap_share"], 1.0)

    def test_no_counter_increase_is_not_a_stop(self) -> None:
        laps = _field()
        for r in laps:
            if r["vehicle_idx"] == 99:
                r["num_pit_stops_end"] = 0
        self.assertEqual(stops_from_opponent_laps(laps, [], circuit="X", session_uid=1), [])

    def test_missing_lap_time_is_skipped(self) -> None:
        laps = _field()
        for r in laps:
            if r["vehicle_idx"] == 99 and r["lap_number"] == 6:
                r["lap_time_ms"] = None
        self.assertEqual(stops_from_opponent_laps(laps, [], circuit="X", session_uid=1), [])

    def test_too_few_reference_cars_is_skipped(self) -> None:
        laps = [r for r in _field() if r["vehicle_idx"] in (0, 1, 99)]
        self.assertEqual(stops_from_opponent_laps(laps, [], circuit="X", session_uid=1), [])


if __name__ == "__main__":
    unittest.main()
