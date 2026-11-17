"""Synthetic rain crossover replays (simulate-level, not full UDP)."""
from __future__ import annotations

import unittest

from telemetry.wet_crossover import assess


class SyntheticRainScenarios(unittest.TestCase):
    """Each scenario names the lap where crossover assess returns BOX."""

    def test_forecast_true_boxes_mid_race(self) -> None:
        snap = {
            "current_wet": True,
            "forecast_samples": [{"wet": True, "rain_percentage": 75, "minutes_ahead": 10, "weather_code": 3}],
        }
        field = {i: (7, 2) for i in range(1, 6)}
        trace = assess(
            live_lap=18,
            total_laps=40,
            current_compound=17,
            weather=3,
            weather_snapshot=snap,
            field_tyres=field,
            player_index=21,
            pace_trend_ms=1000.0,
            pit_context=None,
        )
        self.assertEqual((trace.get("decision") or {}).get("call"), "BOX")
        self.assertEqual(trace.get("rule"), "slick_to_inters")

    def test_false_alarm_stays_out(self) -> None:
        snap = {"forecast_samples": [{"wet": False, "rain_percentage": 15, "minutes_ahead": 12, "weather_code": 2}]}
        trace = assess(
            live_lap=18,
            total_laps=40,
            current_compound=17,
            weather=0,
            weather_snapshot=snap,
            field_tyres=None,
            player_index=21,
            pace_trend_ms=None,
            pit_context=None,
        )
        self.assertIsNone(trace.get("decision"))

    def test_drying_holds_inters(self) -> None:
        field = {i: (17, 2) if i < 9 else (7, 2) for i in range(1, 12)}
        snap = {"current_wet": False, "forecast_samples": []}
        field_laps = {
            i: [83_000.0] if field[i][0] == 17 else [86_000.0]
            for i in range(1, 12)
        }
        trace = assess(
            live_lap=25,
            total_laps=50,
            current_compound=7,
            weather=1,
            weather_snapshot=snap,
            field_tyres=field,
            field_laps=field_laps,
            player_index=21,
            pace_trend_ms=900.0,
            pit_context=None,
        )
        self.assertEqual(trace.get("rule"), "inters_to_slick")
        self.assertIsNotNone(trace.get("decision"))

    def test_last_two_laps_no_optional_box(self) -> None:
        snap = {"forecast_samples": [{"wet": True, "rain_percentage": 90, "minutes_ahead": 2, "weather_code": 4}]}
        field = {i: (7, 1) for i in range(1, 6)}
        trace = assess(
            live_lap=39,
            total_laps=40,
            current_compound=17,
            weather=0,
            weather_snapshot=snap,
            field_tyres=field,
            player_index=21,
            pace_trend_ms=500.0,
            pit_context=None,
        )
        reasons = trace.get("insufficient_evidence") or []
        self.assertTrue("last_laps_protected" in reasons or "too_few_laps_remaining" in reasons)

    def test_heavy_rain_to_wets(self) -> None:
        field = {i: (8, 1) for i in range(1, 10)}
        snap = {"current_wet": True, "forecast_samples": []}
        trace = assess(
            live_lap=22,
            total_laps=45,
            current_compound=17,
            weather=5,
            weather_snapshot=snap,
            field_tyres=field,
            player_index=21,
            pace_trend_ms=2000.0,
            pit_context=None,
        )
        self.assertEqual((trace.get("decision") or {}).get("target_compound"), 8)