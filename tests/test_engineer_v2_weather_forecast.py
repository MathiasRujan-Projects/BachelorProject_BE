"""Engineer V2 weather forecast answers from live session telemetry only."""
from __future__ import annotations

import os
import unittest

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"

from telemetry.engineer_v2.contract import Dialogue, Fact, RaceFacts  # noqa: E402
from telemetry.engineer_v2.conversation import ConversationLayer  # noqa: E402
from telemetry.engineer_v2.llm import FakeLlm  # noqa: E402
from telemetry.engineer_v2.llm import UNKNOWN  # noqa: E402
from telemetry.engineer_v2.weather_speech import speak_forecast  # noqa: E402


def _weather_fact(**extra) -> Fact:
    payload = {
        "freshness_status": "fresh",
        "condition": "Clear",
        "track_temperature_c": 32,
        "forecast_samples": [
            {
                "minutes_ahead": 15,
                "weather_condition": "Light rain",
                "weather_code": 3,
                "wet": True,
                "rain_percentage": 40,
                "track_temperature_c": 28,
                "track_temperature_change": "falling",
            }
        ],
        "forecast_accuracy": "game_marks_approximate",
    }
    payload.update(extra)
    return Fact(payload, "live_udp", True)


class WeatherForecastTests(unittest.TestCase):
    def test_forecast_with_samples(self) -> None:
        facts = RaceFacts(weather=_weather_fact())
        spoken = ConversationLayer().reply("What's the forecast?", facts, Dialogue())
        self.assertIn("light rain", spoken.text.lower())
        self.assertIn("fifteen", spoken.text.lower())
        self.assertIn("forty percent", spoken.text.lower())
        self.assertNotIn("clear", spoken.text.lower())

    def test_forecast_without_samples_is_unavailable(self) -> None:
        facts = RaceFacts(weather=_weather_fact(forecast_samples=[]))
        spoken = ConversationLayer().reply("What's the forecast?", facts, Dialogue())
        self.assertIn("forecast", spoken.text.lower())
        self.assertIn("don't have", spoken.text.lower())

    def test_partial_sample_missing_minutes_is_unavailable(self) -> None:
        facts = RaceFacts(
            weather=_weather_fact(
                forecast_samples=[{"weather_condition": "Overcast", "rain_percentage": 0, "wet": False}]
            )
        )
        self.assertIsNone(speak_forecast({"freshness_status": "fresh", "forecast_samples": facts.weather.value["forecast_samples"]}))
        spoken = ConversationLayer().reply("Is it going to rain?", facts, Dialogue())
        self.assertIn("don't have", spoken.text.lower())

    def test_italian_forecast_phrase_classifies(self) -> None:
        self.assertEqual(FakeLlm().classify_intent("C'e pioggia in previsione?"), "WEATHER")

    def test_current_weather_still_works_with_string_fact(self) -> None:
        facts = RaceFacts(weather=Fact("Clear", "live_udp", True))
        spoken = ConversationLayer().reply("What's the weather?", facts, Dialogue())
        self.assertIn("clear", spoken.text.lower())

    def test_air_temperature_unavailable_does_not_quote_clear(self) -> None:
        facts = RaceFacts(weather=_weather_fact(air_temperature_c=None))
        spoken = ConversationLayer().reply("What's the air temperature?", facts, Dialogue())
        self.assertIn("air temperature not available", spoken.text.lower())
        self.assertNotIn("clear", spoken.text.lower())

    def test_forecast_without_rain_percent_does_not_claim_no_rain(self) -> None:
        snap = {
            "freshness_status": "fresh",
            "forecast_samples": [
                {
                    "minutes_ahead": 12,
                    "weather_condition": "Overcast",
                    "wet": False,
                }
            ],
        }
        text = speak_forecast(snap)
        self.assertIsNotNone(text)
        self.assertIn("overcast", text.lower())
        self.assertNotIn("no rain", text.lower())

    def test_non_numeric_forecast_minutes_returns_none(self) -> None:
        snap = {
            "freshness_status": "fresh",
            "forecast_samples": [
                {
                    "minutes_ahead": "soon",
                    "weather_condition": "Overcast",
                    "wet": False,
                    "rain_percentage": 0,
                }
            ],
        }
        self.assertIsNone(speak_forecast(snap))

    def test_quanto_tempo_is_not_weather(self) -> None:
        self.assertEqual(FakeLlm().classify_intent("Quanto tempo per il giro?"), UNKNOWN)


if __name__ == "__main__":
    unittest.main()