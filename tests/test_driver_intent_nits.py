import unittest
from unittest import mock

from telemetry.voice_talkback.driver_intent import _alt_wear_pct, _spoken_sentences
from telemetry.voice_talkback.driver_intent import answer_driver_intent
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.understand import understand
from tests.test_engineer_v2_tools_race import _synthetic_20_car
from tests.test_phase5_review_outcomes import PlanForPitToolTests


class DriverIntentNitTests(unittest.TestCase):
    def test_spoken_sentences_capitalizes_rest(self) -> None:
        text = _spoken_sentences(
            ["Stop lap 20.", "Versus current plan, 1.0 s cost.", "Then to the end", "Projected stint end wear 44%"]
        )
        self.assertIn("Then to the end.", text)
        self.assertNotIn("..", text)

    def test_alt_wear_reads_stint_wear_end_pct(self) -> None:
        result = {
            "wear_projection_end_pct": None,
            "best_alternative_plan": {"stint_wear_end_pct": [30.0, 55.0]},
        }
        self.assertEqual(_alt_wear_pct(result, refused=True), 55.0)

    def test_refusal_reason_no_double_period(self) -> None:
        brief = PlanForPitToolTests()._live_brief()
        telem, _ = _synthetic_20_car()
        ctx = build_context(telem, brief)
        q = "I want soft tyres on lap 24"
        u = understand(q)
        with mock.patch("telemetry.strategy_model.load_prior", return_value=None):
            ans = answer_driver_intent(ctx, q, u)
        if "don't work" in ans.text.lower():
            self.assertNotIn("..", ans.text)
            self.assertRegex(ans.text, r"don't work here: [^.]+\. Best is")

    def test_pit_on_lap_20_sentence_pacing(self) -> None:
        brief = PlanForPitToolTests()._live_brief()
        telem, _ = _synthetic_20_car()
        ctx = build_context(telem, brief)
        with mock.patch("telemetry.strategy_model.load_prior", return_value=None):
            ans = answer_driver_intent(ctx, "I want to pit on lap 20", understand("I want to pit on lap 20"))
        self.assertIn("Then to the end.", ans.text)
        self.assertNotIn("..", ans.text)


if __name__ == "__main__":
    unittest.main()