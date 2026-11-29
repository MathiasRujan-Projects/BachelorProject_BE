"""Hungaroring 29 Nov 2026 — lap clock display, LLM scrub, damage radio wording."""
from __future__ import annotations

import unittest

from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.grounding_enrich import display_lap_time, enrich_lap_ms, format_lap_clock_ms
from telemetry.engineer_v2.tool_fallback import polish_driver_speech
from telemetry.engineer_v2.tool_fallback import compose_tool_fallback
from telemetry.phase5_damage import damage_information_line
from telemetry.spoken_text import (
    expand_lap_clocks_for_tts,
    normalize_raw_lap_times_in_text,
    prepare_for_tts,
    scrub_phase_labels_in_radio,
)
from telemetry.voice_talkback.context import RaceContext
from telemetry.voice_talkback.query import answer_text


class DisplayLapClockTests(unittest.TestCase):
    def test_display_lap_at_least_one_minute(self) -> None:
        self.assertEqual(display_lap_time(81_432), "1:21.432")
        self.assertEqual(format_lap_clock_ms(81_432), "1:21.432")

    def test_rules_fast_opponent_lap_uses_colon(self) -> None:
        ctx = RaceContext(
            session_live=True,
            field_cars=[
                {
                    "name": "Charles Leclerc",
                    "player": False,
                    "last_lap_time_ms": 81_432,
                    "position": 4,
                    "vehicle_idx": 2,
                },
            ],
        )
        spoken = answer_text("What was Leclerc's last lap?", ctx)
        self.assertIn("1:21.432", spoken.text)
        self.assertNotRegex(spoken.text.lower(), r"eighty|seconds")

    def test_llm_raw_seconds_scrubbed_to_colon(self) -> None:
        raw = "Your last lap was 81.432 seconds."
        fixed = polish_driver_speech(raw, RaceFacts())
        self.assertIn("1:21.432", fixed)
        self.assertNotIn("81.432 seconds", fixed)

    def test_delta_phrases_untouched(self) -> None:
        text = "You were 1:13.994, Norris 1:15.961, so 2.0 seconds faster."
        self.assertEqual(normalize_raw_lap_times_in_text(text), text)
        self.assertIn("2.0 seconds faster", polish_driver_speech(text, RaceFacts()))

    def test_gap_behind_not_converted(self) -> None:
        text = "You are about 65 seconds behind at the flag."
        self.assertEqual(normalize_raw_lap_times_in_text(text), text)

    def test_tts_expands_colon_not_display(self) -> None:
        display = "LECLERC's last lap was 1:21.432."
        tts = prepare_for_tts(display)
        self.assertNotRegex(tts, r"\d:\d{2}\.\d")
        self.assertIn("twenty-one", tts.lower())


class ToolFallbackLapTests(unittest.TestCase):
    def test_tool_fallback_player_lap_colon(self) -> None:
        rows = [
            {
                "name": "get_player_lap_history",
                "available": True,
                "result": {"laps": [{"lap_time_ms": 81_432}]},
            }
        ]
        spoken = compose_tool_fallback(
            "What was my last lap?",
            "PLAYER_PACE",
            rows,
            snapshot={},
            brief={},
        )
        self.assertIsNotNone(spoken)
        assert spoken is not None
        self.assertIn("1:21.432", spoken)

    def test_grounding_enrich_prefers_lap_clock(self) -> None:
        extra = enrich_lap_ms(81_432)
        self.assertEqual(extra["lap_clock"], "1:21.432")
        self.assertIn("1:21.432", extra["spoken_phrases"])


class DamageRadioWordingTests(unittest.TestCase):
    def test_damage_line_no_phase_label(self) -> None:
        line = damage_information_line(
            ["Front wing 51%"],
            {"call": "STAY_OUT", "cost_basis": {"damage_unrepaired_ms": 3200}},
        )
        self.assertIsNotNone(line)
        assert line is not None
        self.assertNotIn("Phase", line)
        self.assertIn("stay out", line.lower())

    def test_scrub_phase_says_from_leaked_text(self) -> None:
        self.assertNotIn("Phase", scrub_phase_labels_in_radio("Phase 5 says stay out. Window open."))


if __name__ == "__main__":
    unittest.main()