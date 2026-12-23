"""Wet radio dedupe and crossover reminders."""
from __future__ import annotations

import unittest

from telemetry.strategy_sim import INTER_COMPOUND
from telemetry.wet_weather_radio import _forecast_ready_suffix, append_wet_weather_hits


class WetCrossoverRadioTests(unittest.TestCase):
    def test_forecast_suffix_on_box_lap_on_inters(self) -> None:
        suffix = _forecast_ready_suffix(track_wet=False, current_compound=INTER_COMPOUND, box_call_lap=True)
        self.assertIn("Keep inters at the stop", suffix)
        self.assertNotIn("Stay on", suffix)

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
            live_lap=16,
            schedule_lap=15,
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
        chosen, speak = select_call(hits, memory, 15)
        self.assertTrue(speak)
        self.assertEqual(chosen.get("code"), "weather:crossover_box")

    def test_merge_fuel_into_crossover_before_select(self) -> None:
        from telemetry.radio_importance import select_call
        from telemetry.wet_weather_radio import merge_fuel_critical_into_wet_crossover

        memory: dict = {"topics": {}}
        hits = [
            {"score": 5, "code": "weather:crossover_box", "priority_code": "box", "line": "Box this lap for wets.", "token": "x"},
            {"score": 5, "code": "fuel_critical", "line": "Fuel is critical. Save fuel now.", "token": "critical"},
        ]
        hits = merge_fuel_critical_into_wet_crossover(hits)
        chosen, speak = select_call(hits, memory, 14)
        self.assertTrue(speak)
        self.assertEqual(chosen.get("code"), "weather:crossover_box")
        self.assertIn("Fuel is critical", chosen.get("line") or "")

    def test_merge_fuel_into_repair_crossover_and_repair(self) -> None:
        from telemetry.wet_weather_radio import merge_fuel_critical_hits

        hits = [
            {"code": "repair:wing", "line": "Box this lap. Front wing.", "score": 5},
            {"code": "weather:crossover_box", "line": "Box this lap for inters.", "score": 5, "priority_code": "box"},
            {"code": "fuel_critical", "line": "Fuel is critical. Save fuel now.", "score": 5},
        ]
        merged = merge_fuel_critical_hits(hits)
        repair = next(h for h in merged if str(h.get("code")).startswith("repair:"))
        cross = next(h for h in merged if h.get("code") == "weather:crossover_box")
        self.assertIn("Fuel is critical", repair["line"])
        self.assertNotIn("Fuel is critical", cross["line"])
        self.assertFalse(any(h.get("code") == "fuel_critical" for h in merged))

    def test_merge_fuel_into_repair_before_select(self) -> None:
        from telemetry.radio_importance import select_call
        from telemetry.wet_weather_radio import merge_fuel_critical_into_repair

        memory: dict = {"topics": {}}
        hits = [
            {"score": 5, "code": "repair:wing", "line": "Box this lap. Front wing.", "token": "wing"},
            {"score": 5, "code": "fuel_critical", "line": "Fuel is critical. Save fuel now.", "token": "critical"},
        ]
        hits = merge_fuel_critical_into_repair(hits)
        chosen, speak = select_call(hits, memory, 20)
        self.assertTrue(speak)
        self.assertTrue(str(chosen.get("code") or "").startswith("repair:"))
        self.assertIn("Fuel is critical", chosen.get("line") or "")
        self.assertFalse(any(h.get("code") == "fuel_critical" for h in hits))