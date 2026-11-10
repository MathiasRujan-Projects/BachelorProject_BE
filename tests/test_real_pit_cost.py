"""Real-F1 pit cost under green / VSC / SC: periods from race control, stop classification, summary."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.real_pit_cost import (  # noqa: E402
    GREEN,
    RED,
    SC,
    VSC,
    classify_stop,
    periods_from_race_control,
    stops_from_openf1,
    suggested_factors,
    summarize,
)

T0 = datetime(2025, 3, 2, 15, 0, 0, tzinfo=timezone.utc)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def iso(seconds: float) -> str:
    return at(seconds).isoformat()


def msg(seconds: float, category: str, text: str, flag: str | None = None, scope: str | None = None) -> dict:
    return {"date": iso(seconds), "category": category, "message": text, "flag": flag, "scope": scope}


class PeriodsTests(unittest.TestCase):
    def test_sc_runs_from_deployed_to_track_clear(self) -> None:
        periods = periods_from_race_control(
            [
                msg(100, "SafetyCar", "SAFETY CAR DEPLOYED"),
                msg(200, "SafetyCar", "SAFETY CAR IN THIS LAP"),
                msg(230, "Flag", "TRACK CLEAR", "CLEAR", "Track"),
            ]
        )
        self.assertEqual(periods, [(at(100), at(230), SC)])

    def test_vsc_and_red_flag(self) -> None:
        periods = periods_from_race_control(
            [
                msg(50, "SafetyCar", "VIRTUAL SAFETY CAR DEPLOYED"),
                msg(90, "SafetyCar", "VIRTUAL SAFETY CAR ENDING"),
                msg(100, "Flag", "TRACK CLEAR", "CLEAR", "Track"),
                msg(300, "Flag", "RED FLAG", "RED", "Track"),
                msg(500, "Flag", "TRACK CLEAR", "CLEAR", "Track"),
            ]
        )
        self.assertEqual(periods, [(at(50), at(100), VSC), (at(300), at(500), RED)])

    def test_sc_replaces_vsc_and_vsc_does_not_replace_sc(self) -> None:
        periods = periods_from_race_control(
            [
                msg(10, "SafetyCar", "VIRTUAL SAFETY CAR DEPLOYED"),
                msg(40, "SafetyCar", "SAFETY CAR DEPLOYED"),
                msg(60, "SafetyCar", "VIRTUAL SAFETY CAR DEPLOYED"),
                msg(90, "Flag", "TRACK CLEAR", "CLEAR", "Track"),
            ]
        )
        self.assertEqual(periods, [(at(10), at(40), VSC), (at(40), at(90), SC)])

    def test_open_period_closes_at_last_message(self) -> None:
        periods = periods_from_race_control(
            [msg(10, "SafetyCar", "SAFETY CAR DEPLOYED"), msg(70, "Flag", "CHEQUERED FLAG", "CHEQUERED", "Track")]
        )
        self.assertEqual(periods, [(at(10), at(70), SC)])

    def test_no_periods_without_messages(self) -> None:
        self.assertEqual(periods_from_race_control([]), [])


class ClassifyTests(unittest.TestCase):
    periods = [(at(100), at(300), SC), (at(600), at(650), VSC), (at(900), at(1000), RED)]

    def test_green_when_nothing_overlaps(self) -> None:
        self.assertEqual(classify_stop((at(0), at(90)), (at(60), at(85)), self.periods), (GREEN, 0.0))

    def test_sc_when_lane_is_under_sc(self) -> None:
        period, share = classify_stop((at(80), at(280)), (at(150), at(175)), self.periods)
        self.assertEqual(period, SC)
        self.assertAlmostEqual(share, 180 / 200)

    def test_stop_entering_before_sc_is_dropped(self) -> None:
        period, _ = classify_stop((at(60), at(160)), (at(85), at(110)), self.periods)
        self.assertIsNone(period)

    def test_vsc(self) -> None:
        period, _ = classify_stop((at(590), at(680)), (at(610), at(635)), self.periods)
        self.assertEqual(period, VSC)

    def test_red_flag_is_dropped(self) -> None:
        self.assertEqual(classify_stop((at(880), at(1010)), (at(950), at(975)), self.periods), (None, 0.0))


def _lap(driver: int, lap: int, start: float, duration: float | None, out: bool = False) -> dict:
    return {
        "driver_number": driver,
        "lap_number": lap,
        "date_start": iso(start),
        "lap_duration": duration,
        "is_pit_out_lap": out,
    }


def _race(slow_from: float | None = None) -> tuple[list[dict], list[dict]]:
    """Ten drivers, laps of 90 s; driver 99 pits on lap 5 (in-lap 95, out-lap 100: cost 15 s)."""
    laps: list[dict] = []
    for d in range(1, 11):
        for lap in range(1, 9):
            laps.append(_lap(d, lap, (lap - 1) * 90.0, 90.0))
    laps = [r for r in laps]
    laps.extend(_lap(99, lap, (lap - 1) * 90.0, 90.0) for lap in range(1, 9) if lap not in (5, 6))
    laps.append(_lap(99, 5, 360.0, 95.0))
    laps.append(_lap(99, 6, 455.0, 100.0, out=True))
    pits = [{"driver_number": 99, "lap_number": 5, "date": iso(455.0 + 22.0), "lane_duration": 22.0, "stop_duration": 2.6}]
    return laps, pits


class StopsTests(unittest.TestCase):
    def test_green_stop_cost_is_the_extra_time_over_the_field(self) -> None:
        laps, pits = _race()
        stops = stops_from_openf1(laps, pits, [], year=2025, circuit="X", event="X")
        self.assertEqual(len(stops), 1)
        s = stops[0]
        self.assertEqual(s["period"], GREEN)
        self.assertAlmostEqual(s["cost_s"], 15.0)
        self.assertEqual(s["lane_s"], 22.0)
        self.assertEqual(s["stop_s"], 2.6)

    def test_stop_under_sc_is_labelled_with_its_lap_share(self) -> None:
        laps, pits = _race()
        messages = [
            msg(300, "SafetyCar", "SAFETY CAR DEPLOYED"),
            msg(700, "Flag", "TRACK CLEAR", "CLEAR", "Track"),
        ]
        stops = stops_from_openf1(laps, pits, messages, year=2025, circuit="X", event="X")
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["period"], SC)
        self.assertEqual(stops[0]["lap_share"], 1.0)

    def test_stop_without_a_pit_out_lap_is_skipped(self) -> None:
        laps, pits = _race()
        for r in laps:
            r["is_pit_out_lap"] = False
        self.assertEqual(stops_from_openf1(laps, pits, [], year=2025, circuit="X", event="X"), [])

    def test_missing_lap_time_is_skipped(self) -> None:
        laps, pits = _race()
        for r in laps:
            if r["driver_number"] == 99 and r["lap_number"] == 6:
                r["lap_duration"] = None
        self.assertEqual(stops_from_openf1(laps, pits, [], year=2025, circuit="X", event="X"), [])

    def test_too_few_reference_drivers_is_skipped(self) -> None:
        laps, pits = _race()
        laps = [r for r in laps if r["driver_number"] in (1, 2, 3, 99)]
        self.assertEqual(stops_from_openf1(laps, pits, [], year=2025, circuit="X", event="X"), [])


def _stop(period: str, cost: float, circuit: str = "A", share: float = 1.0) -> dict:
    return {
        "period": period,
        "cost_s": cost,
        "circuit": circuit,
        "lap_share": share,
        "lane_s": cost,
        "stop_s": 2.5,
    }


class SummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stops = (
            [_stop(GREEN, 20.0) for _ in range(6)]
            + [_stop(SC, c) for c in (10.0, 12.0, 14.0, 16.0)]
            + [_stop(VSC, c) for c in (16.0, 17.0)]
            + [_stop(SC, 5.0, share=0.2)]
        )

    def test_ratio_is_relative_to_the_green_median_of_the_circuit(self) -> None:
        summary = summarize(self.stops)
        self.assertEqual(summary["periods"][GREEN]["n"], 6)
        sc = summary["periods"][SC]
        self.assertEqual(sc["n"], 4)  # the 20 % lap share stop is excluded
        self.assertAlmostEqual(sc["ratio"]["p50"], 13.0 / 20.0)
        self.assertAlmostEqual(summary["periods"][VSC]["ratio"]["p50"], 16.5 / 20.0)

    def test_lap_share_zero_keeps_every_stop(self) -> None:
        self.assertEqual(summarize(self.stops, min_lap_share=0.0)["periods"][SC]["n"], 5)

    def test_circuit_without_enough_green_stops_gets_no_ratio(self) -> None:
        stops = [_stop(GREEN, 20.0) for _ in range(2)] + [_stop(SC, 12.0) for _ in range(3)]
        self.assertNotIn("ratio", summarize(stops)["periods"][SC])

    def test_suggested_factors_use_the_quartiles(self) -> None:
        factors = suggested_factors(summarize(self.stops))
        self.assertLessEqual(factors[SC]["low"], factors[SC]["central"])
        self.assertLessEqual(factors[SC]["central"], factors[SC]["high"])
        self.assertEqual(factors[SC]["n"], 4)


if __name__ == "__main__":
    unittest.main()
