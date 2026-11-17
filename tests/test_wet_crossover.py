"""Wet crossover rules, hysteresis, and dry-path isolation."""
from __future__ import annotations

import unittest

from telemetry.strategy_sim import INTER_COMPOUND, WET_COMPOUND
from telemetry.wet_crossover import DEFAULT_CONFIG, assess, wet_candidates_active


class WetCandidatesTests(unittest.TestCase):
    def test_dry_session_weather_byte_only(self) -> None:
        snap = {"current_wet": True, "forecast_samples": []}
        self.assertFalse(wet_candidates_active(3, snap, None, current_compound=17))

    def test_player_on_inters_arms_crossover_path(self) -> None:
        snap = {"current_wet": False, "forecast_samples": []}
        self.assertTrue(wet_candidates_active(0, snap, None, current_compound=INTER_COMPOUND))

    def test_forecast_arms(self) -> None:
        snap = {
            "current_wet": False,
            "forecast_samples": [
                {"wet": True, "rain_percentage": 60, "minutes_ahead": 12, "weather_code": 3},
            ],
        }
        self.assertTrue(wet_candidates_active(0, snap, None))


class BestForecastTests(unittest.TestCase):
    def test_current_wet_keeps_rain_percentage_not_weather_code(self) -> None:
        from telemetry.wet_crossover import _best_forecast

        snap = {
            "current_wet": True,
            "current_weather_code": 3,
            "current_rain_percentage": 71,
            "forecast_samples": [{"wet": True, "rain_percentage": 71, "minutes_ahead": 5, "weather_code": 3}],
        }
        eta, pct, wet = _best_forecast(snap)
        self.assertEqual(eta, 0)
        self.assertEqual(pct, 71)
        self.assertTrue(wet)


class AssessTests(unittest.TestCase):
    def test_hysteresis_blocks_flip(self) -> None:
        field = {i: (INTER_COMPOUND, 2) for i in range(1, 10)}
        snap = {
            "current_wet": True,
            "forecast_samples": [{"wet": True, "rain_percentage": 70, "minutes_ahead": 5, "weather_code": 3}],
        }
        previous = {"armed_compound": str(WET_COMPOUND), "armed_lap": 20}
        trace = assess(
            live_lap=21,
            total_laps=40,
            current_compound=17,
            weather=3,
            weather_snapshot=snap,
            field_tyres=field,
            player_index=0,
            pace_trend_ms=900.0,
            pit_context=None,
            previous=previous,
        )
        self.assertIn("hysteresis", trace.get("insufficient_evidence") or [])

    def test_last_laps_protected(self) -> None:
        snap = {"current_wet": False, "forecast_samples": [{"wet": True, "rain_percentage": 80, "minutes_ahead": 8, "weather_code": 4}]}
        field = {i: (INTER_COMPOUND, 1) for i in range(1, 12)}
        trace = assess(
            live_lap=39,
            total_laps=40,
            current_compound=17,
            weather=0,
            weather_snapshot=snap,
            field_tyres=field,
            player_index=0,
            pace_trend_ms=None,
            pit_context=None,
        )
        reasons = trace.get("insufficient_evidence") or []
        self.assertTrue("last_laps_protected" in reasons or "too_few_laps_remaining" in reasons)

    def test_forecast_alone_does_not_box(self) -> None:
        field = {i: (INTER_COMPOUND, 1) for i in range(1, 8)}
        snap = {
            "current_wet": False,
            "forecast_samples": [
                {"wet": True, "rain_percentage": 70, "minutes_ahead": 10, "weather_code": 3},
            ],
        }
        trace = assess(
            live_lap=20,
            total_laps=50,
            current_compound=17,
            weather=0,
            weather_snapshot=snap,
            field_tyres=field,
            player_index=0,
            pace_trend_ms=1200.0,
            pit_context=None,
        )
        self.assertIsNone(trace.get("decision"))

    def test_overcast_rain_now_requires_field_pace(self) -> None:
        field = {i: (INTER_COMPOUND, 1) if i < 6 else (17, 1) for i in range(1, 11)}
        snap = {
            "current_wet": False,
            "current_rain_percentage": 80,
            "forecast_samples": [{"wet": False, "rain_percentage": 80, "minutes_ahead": 0, "weather_code": 2}],
        }
        trace_dry = assess(
            live_lap=20,
            total_laps=50,
            current_compound=17,
            weather=2,
            weather_snapshot=snap,
            field_tyres={i: (17, 1) for i in range(1, 11)},
            player_index=0,
            pace_trend_ms=1200.0,
            pit_context=None,
            field_laps={i: [84_000.0] for i in range(1, 11)},
        )
        self.assertIsNone(trace_dry.get("decision"))
        field_laps = {i: [81_500.0] if field[i][0] == INTER_COMPOUND else [84_000.0] for i, _ in field.items()}
        trace = assess(
            live_lap=20,
            total_laps=50,
            current_compound=17,
            weather=2,
            weather_snapshot=snap,
            field_tyres=field,
            player_index=0,
            pace_trend_ms=None,
            pit_context=None,
            field_laps=field_laps,
        )
        self.assertEqual((trace.get("decision") or {}).get("target_compound"), INTER_COMPOUND)

    def test_slick_to_inters_with_field_on_wet_track(self) -> None:
        field = {i: (INTER_COMPOUND, 1) for i in range(1, 8)}
        snap = {"current_wet": True, "current_weather_code": 3, "forecast_samples": []}
        trace = assess(
            live_lap=20,
            total_laps=50,
            current_compound=17,
            weather=3,
            weather_snapshot=snap,
            field_tyres=field,
            player_index=0,
            pace_trend_ms=1200.0,
            pit_context=None,
        )
        decision = trace.get("decision")
        self.assertIsInstance(decision, dict)
        self.assertEqual(decision.get("target_compound"), INTER_COMPOUND)


class VoiceCrossoverTests(unittest.TestCase):
    def test_weather_strategy_uses_phase5_crossover(self) -> None:
        from telemetry.voice_talkback.context import RaceContext
        from telemetry.voice_talkback.query import answer

        ctx = RaceContext(
            session_uid="42",
            session_live=True,
            decision_fresh=True,
            strategy={
                "call": "BOX",
                "wet_crossover": {
                    "decision": {"target_compound_name": "Intermediate"},
                    "rule": "slick_to_inters",
                },
            },
            action="BOX",
        )
        spoken = answer("WEATHER_STRATEGY", ctx)
        self.assertIn("box this lap", spoken.text.lower())
        self.assertEqual(spoken.authority, "operational")