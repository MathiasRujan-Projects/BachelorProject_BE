"""Montreal 29 Nov 2026 live race — lap clock speech and decision-reason scrub."""
from __future__ import annotations

import unittest

from telemetry.decision_reason_speech import decision_reason_is_internal, scrub_internal_decision_sentences
from telemetry.engineer_v2.conversation import _quote_call, _speak_reason
from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.grounding_enrich import enrich_lap_ms, format_lap_clock_ms
from telemetry.engineer_v2.speech_numbers import spoken_values_grounded
from telemetry.engineer_v2.tool_fallback import polish_driver_speech, scrub_engineer_internals
from telemetry.engineer_v2.tool_fallback import _speak_compare_lap
from telemetry.spoken_text import expand_lap_clocks_for_tts, prepare_for_tts
from telemetry.voice_talkback.player_lap_speech import _single_lap_compare_text


class LapClockSpeechTests(unittest.TestCase):
    def test_rival_compare_uses_colon_format(self) -> None:
        text = _single_lap_compare_text(73_994, 75_961, "Norris")
        self.assertIn("1:13.994", text)
        self.assertIn("1:15.961", text)
        self.assertIn("2.0 seconds faster", text)
        self.assertNotRegex(text, r"You were 74\.0")

    def test_format_lap_clock_ms(self) -> None:
        self.assertEqual(format_lap_clock_ms(74_622), "1:14.622")
        self.assertEqual(format_lap_clock_ms(45_500), "45.500")

    def test_grounding_accepts_colon_lap_times(self) -> None:
        from telemetry.engineer_v2.grounding_enrich import enrich_tool_row_for_grounding

        player = enrich_lap_ms(73_994)
        rival = enrich_lap_ms(75_961)
        rows = enrich_tool_row_for_grounding(
            {
                "name": "compare_lap_times",
                "result": {
                    "player": {"last_lap_time_ms": 73_994, **player},
                    "rival": {"name": "Norris", "last_lap_time_ms": 75_961, **rival},
                },
            }
        )
        allowed = {"tools": [rows], **rows["result"]}
        times_only = "You were 1:13.994, Norris 1:15.961."
        self.assertTrue(spoken_values_grounded(times_only, allowed))
        rival_row = enrich_tool_row_for_grounding(
            {
                "name": "compare_lap_times",
                "result": {
                    "player": {"last_lap_time_ms": 73_994},
                    "rival": {"last_lap_time_ms": 75_961, "name": "Norris"},
                    "delta_s": 1.967,
                },
            }
        )
        allowed_delta = {"tools": [rival_row], **rival_row["result"], "delta_s": 1.967}
        full = "You were 1:13.994, Norris 1:15.961, so 2.0 seconds faster."
        self.assertTrue(spoken_values_grounded(full, allowed_delta))


class ToolFallbackCompareTests(unittest.TestCase):
    def test_speak_compare_lap_uses_colon_clock(self) -> None:
        row = {
            "available": True,
            "result": {
                "player": {"last_lap_time_ms": 73_994},
                "rival": {"last_lap_time_ms": 75_961, "name": "Norris"},
            },
        }
        spoken = _speak_compare_lap(row)
        self.assertIsNotNone(spoken)
        assert spoken is not None
        self.assertIn("1:13.994", spoken)
        self.assertIn("1:15.961", spoken)


class TtsLapClockTests(unittest.TestCase):
    def test_expand_lap_clocks_for_tts(self) -> None:
        raw = "You were 1:13.994, Norris 1:15.961, so 2.0 seconds faster."
        expanded = expand_lap_clocks_for_tts(raw)
        self.assertNotIn("1:13.994", expanded)
        self.assertIn("one thirteen", expanded.lower())
        self.assertIn("one fifteen", expanded.lower())
        self.assertIn("2.0 seconds faster", expanded)

    def test_prepare_for_tts_keeps_grounding_style_before_expand(self) -> None:
        draft = "LECLERC's last lap was 1:14.622."
        tts = prepare_for_tts(draft)
        self.assertNotRegex(tts, r"\d:\d{2}\.\d")
        self.assertIn("fourteen", tts.lower())


class DecisionReasonScrubTests(unittest.TestCase):
    def test_internal_reason_flags(self) -> None:
        self.assertTrue(
            decision_reason_is_internal("tie-margin between ATTACK and PUSH; prefer STAY_OUT")
        )
        self.assertTrue(decision_reason_is_internal("best mode MANAGE_TYRES below min_mode_score (0.093)"))
        self.assertTrue(decision_reason_is_internal("lap is not green; race-pace actions are not applicable"))
        self.assertFalse(decision_reason_is_internal("pace is fine"))
        self.assertFalse(decision_reason_is_internal("in_or_before_window"))

    def test_speak_reason_drops_internals(self) -> None:
        self.assertEqual(_speak_reason("tie-margin between ATTACK and PUSH; prefer STAY_OUT"), "")
        self.assertEqual(
            _speak_reason("lap is not green; race-pace actions are not applicable"),
            "",
        )
        self.assertIn("window", _speak_reason("in_or_before_window").lower())

    def test_quote_call_stay_out_without_engine_debug(self) -> None:
        facts = RaceFacts(
            decision_fresh=True,
            action="STAY_OUT",
            reason="tie-margin between ATTACK and PUSH; prefer STAY_OUT",
        )
        draft = _quote_call(facts)
        self.assertEqual(draft.text, "Stay out.")
        self.assertNotIn("tie", draft.text.lower())
        self.assertNotIn("prefer", draft.text.lower())

    def test_scrub_montreal_leak_strings(self) -> None:
        raw = "Stay out. Tie-margin between ATTACK and PUSH; prefer."
        scrubbed = scrub_engineer_internals(raw)
        self.assertEqual(scrubbed, "Stay out.")
        raw2 = "Stay out. Best mode MANAGE TYRES below min mode score (0.093)"
        self.assertEqual(polish_driver_speech(raw2, RaceFacts(decision_fresh=True, action="STAY_OUT")), "Stay out.")

    def test_scrub_internal_sentences_helper(self) -> None:
        text = scrub_internal_decision_sentences(
            "lap is not green and race-pace actions are not applicable"
        )
        self.assertEqual(text, "")


if __name__ == "__main__":
    unittest.main()