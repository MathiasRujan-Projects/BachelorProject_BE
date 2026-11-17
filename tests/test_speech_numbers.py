"""Value-based speech number parsing for tool grounding."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.engineer_v2.speech_numbers import spoken_numeric_unparsed, spoken_numeric_values, spoken_values_grounded
from telemetry.engineer_v2.tool_orchestrator import tool_results_grounded


class SpeechNumberParserTests(unittest.TestCase):
    def test_glued_and_decimal_parses(self) -> None:
        self.assertEqual(spoken_numeric_values("twentyseven"), [27.0])
        self.assertEqual(spoken_numeric_values("ventisette"), [27.0])
        self.assertEqual(spoken_numeric_values("centoventi"), [120.0])
        self.assertEqual(spoken_numeric_values("two point five"), [2.5])
        self.assertEqual(spoken_numeric_values("due virgola cinque"), [2.5])

    def test_italian_elision_parses(self) -> None:
        for word, value in (
            ("ventuno", 21.0),
            ("ventotto", 28.0),
            ("trentuno", 31.0),
            ("quarantotto", 48.0),
            ("cinquantuno", 51.0),
            ("sessantotto", 68.0),
            ("trentatré", 33.0),
        ):
            self.assertEqual(spoken_numeric_values(word), [value], msg=word)

    def test_joiners_compose_scales(self) -> None:
        self.assertEqual(spoken_numeric_values("one hundred and five"), [105.0])
        self.assertEqual(spoken_numeric_values("a hundred and five"), [105.0])
        self.assertEqual(spoken_numeric_values("cento e venti"), [120.0])

    def test_speech_nits_elision_oh_digit_decimal(self) -> None:
        self.assertEqual(spoken_numeric_values("cento e ventuno"), [121.0])
        self.assertEqual(spoken_numeric_values("cento e ventotto"), [128.0])
        self.assertEqual(spoken_numeric_values("cento cinque"), [105.0])
        self.assertAlmostEqual(spoken_numeric_values("point oh five")[0], 0.05)
        self.assertAlmostEqual(spoken_numeric_values("virgola zero cinque")[0], 0.05)
        self.assertEqual(spoken_numeric_values("105 point two"), [105.2])
        self.assertEqual(spoken_numeric_values("105 point 2"), [105.2])
        self.assertEqual(spoken_numeric_values("105 point 2 5"), [105.25])
        self.assertAlmostEqual(spoken_numeric_values("point two 5")[0], 0.25)
        self.assertAlmostEqual(spoken_numeric_values("point o 2")[0], 0.02)
        self.assertAlmostEqual(spoken_numeric_values("point two 0")[0], 0.20)
        self.assertAlmostEqual(spoken_numeric_values("105 point oh two")[0], 105.02)
        self.assertEqual(spoken_numeric_values("105 point two twenty"), [])
        self.assertEqual(spoken_numeric_values("one hundred point 2"), [100.2])
        self.assertTrue(spoken_numeric_unparsed("five point two twenty"))
        self.assertTrue(spoken_numeric_unparsed("105 point two twenty"))

    def test_decimal_fraction_rules(self) -> None:
        self.assertEqual(spoken_numeric_values("one hundred and five point two five"), [105.25])
        self.assertEqual(spoken_numeric_values("twenty and thirty point five"), [])
        self.assertEqual(spoken_numeric_values("twenty point five and thirty point five"), [])
        self.assertTrue(spoken_numeric_unparsed("twenty and thirty point five"))

    def test_scale_decimal_joiner_phrases(self) -> None:
        self.assertEqual(spoken_numeric_values("one hundred and five point two"), [105.2])
        self.assertEqual(spoken_numeric_values("a hundred and five point two"), [105.2])
        self.assertEqual(spoken_numeric_values("cento e cinque virgola due"), [105.2])
        self.assertEqual(spoken_numeric_values("one hundred and five point two second gap"), [105.2])
        self.assertEqual(spoken_numeric_values("two point five second gap"), [2.5])

    def test_lap_five_and_six_not_one_number(self) -> None:
        self.assertEqual(spoken_numeric_values("lap five and six"), [5.0, 6.0])
        self.assertFalse(spoken_numeric_unparsed("lap five and six"))

    def test_article_before_time_unit(self) -> None:
        self.assertEqual(spoken_numeric_values("un secondo"), [1.0])
        self.assertEqual(spoken_numeric_values("a second"), [1.0])
        self.assertEqual(spoken_numeric_values("un secondo e mezzo"), [1.5])
        self.assertEqual(spoken_numeric_values("one and a half seconds"), [1.5])

    def test_ordinals_beyond_place(self) -> None:
        self.assertEqual(spoken_numeric_values("the second car"), [2.0])
        self.assertEqual(spoken_numeric_values("il secondo pilota"), [2.0])

    def test_fail_closed_on_garbled_numeric(self) -> None:
        self.assertTrue(spoken_numeric_unparsed("ventiquarant"))
        rows = [{"name": "t", "basis": {}, "result": {"lap": 44}}]
        self.assertFalse(tool_results_grounded("ventiquarant", rows))

    def test_reviewer_ungrounded_forms(self) -> None:
        rows = [{"name": "t", "basis": {}, "result": {"tyre_wear": 27.5}}]
        for line in ("twentyseven", "cento", "sessanta", "tré", "mezzo secondo", "trentuno", "ventotto"):
            self.assertFalse(tool_results_grounded(line, rows), msg=line)

    def test_elision_grounded_accept_reject(self) -> None:
        grounded = [{"name": "t", "basis": {}, "result": {"lap": 31, "stint_s": 28}}]
        bare = [{"name": "t", "basis": {}, "result": {"tyre_wear": 27.5}}]
        self.assertTrue(tool_results_grounded("Lap trentuno.", grounded))
        self.assertTrue(tool_results_grounded("Gap ventotto seconds.", grounded))
        self.assertFalse(tool_results_grounded("Lap trentuno.", bare))

    def test_joiner_grounding(self) -> None:
        rows = [{"name": "t", "basis": {}, "result": {"distance_m": 105, "gap_m": 120}}]
        self.assertTrue(tool_results_grounded("Offset one hundred and five.", rows))
        self.assertTrue(tool_results_grounded("Gap cento e venti.", rows))
        self.assertFalse(tool_results_grounded("Offset one hundred and five.", [{"name": "t", "basis": {}, "result": {}}]))

    def test_time_article_grounding(self) -> None:
        rows = [{"name": "t", "basis": {}, "result": {"gap_ahead_s": 1.0, "pit_time_s": 1.5}}]
        self.assertTrue(tool_results_grounded("un secondo", rows))
        self.assertTrue(tool_results_grounded("a second", rows))
        self.assertTrue(tool_results_grounded("un secondo e mezzo", rows))
        self.assertTrue(tool_results_grounded("one and a half seconds", rows))
        self.assertFalse(tool_results_grounded("un secondo e mezzo", [{"name": "t", "basis": {}, "result": {"gap_ahead_s": 2.0}}]))

    def test_ordinal_grounding(self) -> None:
        rows = [{"name": "t", "basis": {}, "result": {"position": 2}}]
        self.assertTrue(tool_results_grounded("the second car", rows))
        self.assertTrue(tool_results_grounded("il secondo pilota", rows))
        self.assertTrue(tool_results_grounded("second place", rows))
        self.assertFalse(tool_results_grounded("the second car", [{"name": "t", "basis": {}, "result": {"position": 3}}]))

    def test_homograph_guards_accept(self) -> None:
        rows = [{"name": "t", "basis": {}, "result": {"gap_ahead_s": 2.5, "position": 2}}]
        self.assertTrue(tool_results_grounded("un pit stop", rows))
        self.assertTrue(tool_results_grounded("secondo me", rows))
        self.assertTrue(tool_results_grounded("2.5 second", rows))
        self.assertTrue(tool_results_grounded("second place", rows))

    def test_tens_joiner_stays_separate(self) -> None:
        self.assertEqual(spoken_numeric_values("twenty and thirty"), [20.0, 30.0])
        self.assertEqual(spoken_numeric_values("venti e trenta"), [20.0, 30.0])
        self.assertEqual(spoken_numeric_values("one hundred and five"), [105.0])
        self.assertEqual(spoken_numeric_values("two hundred and thirty"), [230.0])
        self.assertEqual(spoken_numeric_values("cento e venti"), [120.0])

    def test_joiner_fail_closed_multi_and(self) -> None:
        """More than one joiner, or non-unique composition, must not parse as numbers."""
        for phrase in (
            "twenty and one hundred and five",
            "one hundred and twenty and five and six",
            "one hundred and twenty and thirty",
        ):
            self.assertEqual(spoken_numeric_values(phrase), [], msg=phrase)
            self.assertTrue(spoken_numeric_unparsed(phrase), msg=phrase)

    def test_joiner_fail_closed_grounding(self) -> None:
        rows = [{"name": "t", "basis": {}, "result": {"lap": 2105}}]
        self.assertFalse(tool_results_grounded("twenty and one hundred and five", rows))

    def test_joiner_with_trailing_unit(self) -> None:
        self.assertEqual(spoken_numeric_values("one hundred and five seconds"), [105.0])
        self.assertEqual(spoken_numeric_values("a hundred and five seconds"), [105.0])
        self.assertEqual(spoken_numeric_values("twenty and thirty seconds"), [20.0, 30.0])

    def test_singular_second_duration_vs_ordinal(self) -> None:
        self.assertEqual(spoken_numeric_values("one hundred and five second"), [105.0])
        self.assertEqual(spoken_numeric_values("one hundred and five second gap"), [105.0])
        self.assertEqual(spoken_numeric_values("twenty and thirty second gap"), [20.0, 30.0])
        self.assertEqual(spoken_numeric_values("one hundred and five, the second car"), [105.0, 2.0])
        self.assertEqual(spoken_numeric_values("one hundred and five second car"), [105.0, 2.0])
        self.assertEqual(spoken_numeric_values("the second macchina"), [2.0])
        self.assertEqual(spoken_numeric_values("cento e cinque, il secondo pilota"), [105.0, 2.0])
        gap = [{"name": "t", "basis": {}, "result": {"gap_ahead_s": 105.0, "gap_behind_s": 20.0, "lap_b": 30.0}}]
        self.assertTrue(tool_results_grounded("Gap one hundred and five second.", gap))
        self.assertTrue(tool_results_grounded("Gap one hundred and five second gap.", gap))
        self.assertTrue(tool_results_grounded("Offsets twenty and thirty second gap.", gap))
        ordinal = [{"name": "t", "basis": {}, "result": {"distance_m": 105, "position": 2}}]
        self.assertTrue(tool_results_grounded("Offset one hundred and five, the second car.", ordinal))
        rows = [
            {
                "name": "t",
                "basis": {},
                "result": {"gap_ahead_s": 105.0, "gap_behind_s": 20.0, "lap_b": 30.0},
            }
        ]
        self.assertTrue(tool_results_grounded("Gap one hundred and five seconds.", rows))
        self.assertTrue(tool_results_grounded("Offsets twenty and thirty seconds.", rows))

    def test_filler_one_not_measured(self) -> None:
        self.assertEqual(spoken_numeric_values("one moment"), [])
        self.assertEqual(spoken_numeric_values("un attimo"), [])
        self.assertEqual(spoken_numeric_values("un momento"), [])
        self.assertEqual(spoken_numeric_values("copy, one moment"), [])
        rows = [{"name": "t", "basis": {}, "result": {"note": "ok"}}]
        self.assertTrue(tool_results_grounded("Copy, one moment.", rows))

    def test_sec_as_timing(self) -> None:
        self.assertEqual(spoken_numeric_values("one sec"), [1.0])
        self.assertEqual(spoken_numeric_values("a sec"), [1.0])
        self.assertEqual(spoken_numeric_values("un sec"), [1.0])
        self.assertEqual(spoken_numeric_values("gap is one sec"), [1.0])
        self.assertEqual(spoken_numeric_values("one sec and a half"), [1.5])
        rows = [{"name": "t", "basis": {}, "result": {"gap_ahead_s": 1.0}}]
        self.assertTrue(tool_results_grounded("Gap is one sec.", rows))

    def test_lap_five_and_six_grounding(self) -> None:
        both = [{"name": "t", "basis": {}, "result": {"lap_a": 5, "lap_b": 6}}]
        one = [{"name": "t", "basis": {}, "result": {"lap": 5}}]
        self.assertTrue(tool_results_grounded("lap five and six", both))
        self.assertFalse(tool_results_grounded("lap five and six", one))

    def test_delta_rounding_rejects_wear_gap_and_laps(self) -> None:
        payload = {"delta_s": 9.605}
        self.assertFalse(spoken_values_grounded("Wear is 10 percent.", payload))
        self.assertFalse(spoken_values_grounded("The gap is 10 seconds.", payload))
        self.assertFalse(spoken_values_grounded("About 10 laps.", payload))
        self.assertTrue(spoken_values_grounded("About 10 seconds slower.", payload))

    def test_delta_half_up_not_both_nine_and_ten_on_nine_point_five(self) -> None:
        payload = {"delta_s": 9.5}
        self.assertTrue(spoken_values_grounded("About 10 seconds slower.", payload))
        self.assertFalse(spoken_values_grounded("About 9 seconds slower.", payload))
        self.assertFalse(spoken_values_grounded("Nine seconds slower.", payload))

    def test_delta_rejects_lap_time_subjects_and_lap_index_with_seconds(self) -> None:
        payload = {"delta_s": 9.605}
        for line in (
            "Your last lap was 10 seconds slower.",
            "Lap time is 10 seconds slower.",
            "Box on lap 10, about 10 seconds slower.",
        ):
            self.assertFalse(spoken_values_grounded(line, payload), msg=line)
        self.assertTrue(spoken_values_grounded("About 10 seconds slower versus the plan.", payload))


if __name__ == "__main__":
    unittest.main()