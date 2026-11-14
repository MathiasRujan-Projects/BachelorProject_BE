"""Phase 5 pit wording guard on fresh briefs (V1 bridge and conversation)."""
from __future__ import annotations

import os
import unittest

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"

from telemetry.engineer_v2.contract import RaceFacts  # noqa: E402
from telemetry.engineer_v2.conversation import guard_phase5_text  # noqa: E402
from telemetry.engineer_v2.llm import FakeLlm, WEATHER  # noqa: E402


def _stay_out() -> RaceFacts:
    return RaceFacts(decision_fresh=True, action="STAY_OUT", reason="in_or_before_window")


def _box() -> RaceFacts:
    return RaceFacts(decision_fresh=True, action="BOX", reason="mandatory")


class Phase5PitGuardTests(unittest.TestCase):
    def test_stay_out_holds_mixed_window_and_pit_call(self) -> None:
        facts = _stay_out()
        held = guard_phase5_text("The pit window is open. Pit now.", facts)
        self.assertIn("not changed", held.lower())

    def test_stay_out_holds_imperative_probes(self) -> None:
        facts = _stay_out()
        for phrase in (
            "Come in.",
            "Rientra.",
            "Pitting this lap.",
            "Pit on lap 28 for fresh tyres.",
        ):
            with self.subTest(phrase=phrase):
                held = guard_phase5_text(phrase, facts)
                self.assertIn("not changed", held.lower(), msg=phrase)

    def test_stay_out_allows_informational_pit_phrases_only(self) -> None:
        facts = _stay_out()
        for phrase in (
            "The pit window opens on lap 18.",
            "Pit loss is about 21 seconds.",
            "The pit window is still open.",
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(guard_phase5_text(phrase, facts), phrase)

    def test_phase5_stay_out_quote_lines_pass(self) -> None:
        facts = _stay_out()
        for phrase in (
            "Stay out.",
            "Stay out. The pit window is still open.",
            "Stay out. No pit stop needed.",
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(guard_phase5_text(phrase, facts), phrase)

    def test_phase5_box_quote_lines_pass(self) -> None:
        facts = _box()
        for phrase in ("Box this lap.", "BOX. mandatory."):
            with self.subTest(phrase=phrase):
                self.assertEqual(guard_phase5_text(phrase, facts), phrase)

    def test_box_action_skips_residual_pit_hold(self) -> None:
        facts = _box()
        phrase = "Box this lap. Pit crew are ready."
        self.assertEqual(guard_phase5_text(phrase, facts), phrase)

    def test_com_il_tempo_classifies_as_weather(self) -> None:
        self.assertEqual(FakeLlm().classify_intent("Com'è il tempo in pista?"), WEATHER)


if __name__ == "__main__":
    unittest.main()