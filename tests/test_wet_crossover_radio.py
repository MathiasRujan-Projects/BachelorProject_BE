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
        hits = append_wet_weather_hits(
            hits,
            memory,
            weather_snapshot=snap,
            crossover_trace=trace,
            field_tyres={i: (7, 1) for i in range(1, 10)},
            player_index=0,
            live_lap=14,
            pitted=False,
            strategy={"call": "BOX", "call_reason": "wet_crossover"},
            session_weather=3,
        )
        codes = [str(h.get("code")) for h in hits]
        self.assertIn("weather:crossover_box", codes)