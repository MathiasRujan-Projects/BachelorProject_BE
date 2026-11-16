"""Build 2.1 Block 4: fast path, gate, driver intent, accent fold."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.engineer_v2.tools_race import build_race_field, resolve_driver, _fold
from telemetry.voice_talkback.conversation_gate import evaluate_transcript_gate
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.fast_path import is_rules_fast_intent, try_rules_fast_answer
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.understand import understand
from tests.test_engineer_v2_tools_race import _synthetic_20_car
from tests.test_phase5_review_outcomes import PlanForPitToolTests


class Block4ConversationTests(unittest.TestCase):
    def test_radio_check_loud_and_clear(self) -> None:
        telem, brief = _synthetic_20_car()
        ctx = build_context(telem, brief)
        ans = answer_text("radio check", ctx)
        self.assertEqual(understand("radio check").intent, "RADIO_CHECK")
        self.assertEqual(ans.text, "Loud and clear.")

    def test_accent_fold_perez(self) -> None:
        self.assertEqual(_fold("Pérez"), _fold("Perez"))
        telem, brief = _synthetic_20_car()
        for row in telem["participants"]:
            if row["vehicle_idx"] == 15:
                row["name"] = "Sergio Perez"
        field = build_race_field(telem, brief)
        car, kind, _ = resolve_driver("gap with Pérez", field)
        self.assertEqual(kind, "name")
        self.assertIn("Perez", car.get("name") or "")

    def test_empty_transcript_gate(self) -> None:
        self.assertIsNotNone(evaluate_transcript_gate(""))
        self.assertTrue(evaluate_transcript_gate(""))

    def test_fast_path_gap_leader(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=12)
        ctx = build_context(telem, brief)
        q = "gap to the leader"
        self.assertTrue(is_rules_fast_intent(understand(q).intent, q))
        fast = try_rules_fast_answer(q, ctx)
        self.assertIsNotNone(fast)
        assert fast is not None
        self.assertIn("leader", fast.text.lower())

    def test_driver_pit_intent_invokes_plan_for_pit(self) -> None:
        brief = PlanForPitToolTests()._live_brief()
        telem, _ = _synthetic_20_car()
        ctx = build_context(telem, brief)
        q = "box next lap which tyre"
        self.assertEqual(understand(q).intent, "DRIVER_PIT_INTENT")
        with mock.patch("telemetry.strategy_model.load_prior", return_value=None):
            ans = answer_text(q, ctx)
        self.assertEqual(ans.intent, "DRIVER_PIT_INTENT")
        self.assertIn("plan_for_pit", ans.sources)

    def test_pit_window_not_target_lap_time(self) -> None:
        self.assertEqual(understand("pit window").intent, "PIT_WINDOW")
        self.assertEqual(understand("target lap").intent, "TARGET_LAP_TIME")


if __name__ == "__main__":
    unittest.main()