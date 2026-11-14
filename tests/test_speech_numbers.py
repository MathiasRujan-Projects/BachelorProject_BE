"""Value-based speech number parsing for tool grounding."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.engineer_v2.speech_numbers import spoken_numeric_values
from telemetry.engineer_v2.tool_orchestrator import tool_results_grounded


class SpeechNumberParserTests(unittest.TestCase):
    def test_glued_and_decimal_parses(self) -> None:
        self.assertEqual(spoken_numeric_values("twentyseven"), [27.0])
        self.assertEqual(spoken_numeric_values("ventisette"), [27.0])
        self.assertEqual(spoken_numeric_values("centoventi"), [120.0])
        self.assertEqual(spoken_numeric_values("two point five"), [2.5])
        self.assertEqual(spoken_numeric_values("due virgola cinque"), [2.5])

    def test_reviewer_ungrounded_forms(self) -> None:
        rows = [{"name": "t", "basis": {}, "result": {"tyre_wear": 27.5}}]
        for line in ("twentyseven", "cento", "sessanta", "tré", "mezzo secondo"):
            self.assertFalse(tool_results_grounded(line, rows), msg=line)

    def test_homograph_guards_accept(self) -> None:
        rows = [{"name": "t", "basis": {}, "result": {"gap_ahead_s": 2.5, "position": 2}}]
        self.assertTrue(tool_results_grounded("un pit stop", rows))
        self.assertTrue(tool_results_grounded("secondo me", rows))
        self.assertTrue(tool_results_grounded("2.5 second", rows))
        self.assertTrue(tool_results_grounded("second place", rows))


if __name__ == "__main__":
    unittest.main()