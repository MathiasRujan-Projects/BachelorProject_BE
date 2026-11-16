"""Exam default: English answers; Italian understanding; optional F1_ANSWER_ITALIAN."""
from __future__ import annotations

import os
import unittest
from unittest import mock

from telemetry.engineer_v2.request_slots import answer_language, detect_radio_language
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.understand import understand
from tests.test_engineer_v2_tools_race import _synthetic_20_car


class AnswerLanguageTests(unittest.TestCase):
    def test_italian_phrases_still_detected_for_understanding(self) -> None:
        self.assertEqual(detect_radio_language("voglio le dure"), "it")
        self.assertEqual(understand("metto le medie").intent, "DRIVER_PIT_INTENT")

    def test_default_answers_are_english(self) -> None:
        with mock.patch.dict(os.environ, {"F1_ANSWER_ITALIAN": "0"}, clear=False):
            telem, brief = _synthetic_20_car()
            ctx = build_context(telem, brief)
            self.assertEqual(answer_language("mi senti"), "en")
            self.assertEqual(answer_text("mi senti", ctx).text, "Loud and clear.")

    def test_opt_in_italian_answers(self) -> None:
        with mock.patch.dict(os.environ, {"F1_ANSWER_ITALIAN": "1"}, clear=False):
            telem, brief = _synthetic_20_car()
            ctx = build_context(telem, brief)
            self.assertEqual(answer_language("mi senti"), "it")
            self.assertEqual(answer_text("mi senti", ctx).text, "Chiaro e forte.")


if __name__ == "__main__":
    unittest.main()