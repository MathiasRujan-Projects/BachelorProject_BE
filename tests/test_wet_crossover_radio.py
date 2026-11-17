"""Wet radio dedupe and crossover reminders."""
from __future__ import annotations

import unittest

from telemetry.wet_weather_radio import append_wet_weather_hits


class WetCrossoverRadioTests(unittest.TestCase):
    def test_crossover_reminder_every_two_laps(self) -> None:
        memory: dict = {"topics": {"weather_crossover_box": {"token": "slick_to_inters:inters", "armed_lap": 12, "last_queued_lap": 12}}}
        snap = {"freshness_status": "fresh", "forecast_samples": [], "current_wet": True}
        trace = {"decision": {"target_compound": 7, "target_compound_name": "Intermediate"}, "rule": "slick_to_inters"}
        hits: list = []
        strategy = {"call": "BOX", "call_reason": "wet_crossover", "available": True}
        hits = append_wet_weather_hits(
            hits,
            memory,
            weather_snapshot=snap,
            crossover_trace=trace,
            field_tyres={i: (7, 1) for i in range(1, 10)},
            player_index=0,
            live_lap=14,
            pitted=False,
            strategy=strategy,
            session_weather=3,
        )
        from telemetry.radio_importance import select_call
        from telemetry.wet_weather_radio import filter_hits_for_wet_box

        hits = filter_hits_for_wet_box(
            hits + [{"score": 5, "code": "tyres_limit", "line": "Tyres are past the cut.", "token": "limit"}],
            strategy=strategy,
        )
        chosen, speak = select_call(hits, memory, 14)
        self.assertTrue(speak)
        self.assertEqual(chosen.get("code"), "weather:crossover_box")