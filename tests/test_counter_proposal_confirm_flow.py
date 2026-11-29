"""Two-stop counter-proposal confirmation (Hungaroring lap 4 regression)."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_USERDB_ENABLED", "0")

from scripts.eval_driver_questions import build_eval_fixture
from telemetry.race_brief import empty_brief, read_brief, write_brief
from telemetry.voice_talkback.audio_bus import logical_key
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.conversation_gate import evaluate_transcript_gate, reset_gate_state
from telemetry.voice_talkback.driver_plan import apply_plan_overlay, latest_driver_plan
from telemetry.voice_talkback.fast_path import try_rules_fast_answer
from telemetry.voice_talkback.proposal_pending import clear_pending_store, get_pending
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.understand import understand
from telemetry.engineer_v2.contract import RaceFacts


class CounterProposalConfirmFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_pending_store()
        reset_gate_state()

    def tearDown(self) -> None:
        clear_pending_store()
        reset_gate_state()

    def _ctx(self):
        telem, brief = build_eval_fixture()
        return build_context(telem, brief)

    def test_one_stop_or_two_stop_then_natural_confirm(self) -> None:
        ctx = self._ctx()
        session_uid = str(ctx.session_uid)
        q1 = "Should we do a one-stop or a two-stop strategy?"
        first = answer_text(q1, ctx)
        self.assertEqual(first.intent, "PIT_PROPOSAL")
        self.assertIn("Confirm if you want", first.text)
        self.assertIsNotNone(get_pending(session_uid))
        self.assertIn("two-stop", first.text.lower())

        q2 = "Yeah, I can do that. Let's go on a two-stop."
        second = answer_text(q2, ctx, previous=understand(q1))
        self.assertEqual(second.intent, "PIT_PLAN_CONFIRM")
        self.assertNotEqual(second.text.strip(), first.text.strip())
        self.assertIn("switching to the two-stop plan", second.text.lower())
        self.assertNotIn("Confirm if you want", second.text)
        self.assertIsNone(get_pending(session_uid))
        row = latest_driver_plan(session_uid)
        self.assertIsNotNone(row)
        self.assertTrue(row.get("two_stop"))
        self.assertEqual(len(row.get("pit_laps") or []), 2)

        key_prop = logical_key(
            {
                "session_uid": session_uid,
                "lap_number": 4,
                "kind": "talkback",
                "text": first.text,
            }
        )
        key_ack = logical_key(
            {
                "session_uid": session_uid,
                "lap_number": 4,
                "kind": "talkback",
                "text": second.text,
            }
        )
        self.assertNotEqual(key_prop, key_ack)

    def test_bare_confirm_passes_gate_and_confirms(self) -> None:
        ctx = self._ctx()
        session_uid = str(ctx.session_uid)
        answer_text("Should we do a one-stop or a two-stop strategy?", ctx)
        self.assertIsNone(evaluate_transcript_gate("Confirm.", session_uid=session_uid))
        confirmed = answer_text("Confirm.", ctx)
        self.assertEqual(confirmed.intent, "PIT_PLAN_CONFIRM")
        self.assertIn("switching", confirmed.text.lower())

    def test_persisted_brief_overlay_shows_two_stop_plan(self) -> None:
        ctx = self._ctx()
        session_uid = str(ctx.session_uid)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "race_brief.json"
            brief = empty_brief()
            brief["session_uid"] = session_uid
            brief["strategy"] = dict(ctx.strategy or {})
            write_brief(brief, path)
            with mock.patch("telemetry.race_brief.brief_path", return_value=path):
                answer_text("Should we do a one-stop or a two-stop strategy?", ctx)
                answer_text("Confirm.", ctx)
                loaded = read_brief(path, session_uid=session_uid)
            overlay = apply_plan_overlay(loaded, session_uid)
            stops = overlay.get("strategy", {}).get("stops") or []
            self.assertEqual(len(stops), 2)
            plan = str(overlay.get("strategy", {}).get("plan") or "")
            self.assertRegex(plan, r"lap\s+\d+.*lap\s+\d+", plan.lower())

    def test_fast_path_rules_confirm_intent(self) -> None:
        ctx = self._ctx()
        facts = RaceFacts(session_uid=str(ctx.session_uid), decision_fresh=True, action="STAY_OUT")
        answer_text("Should we do a one-stop or a two-stop strategy?", ctx)
        fast = try_rules_fast_answer(
            "Yeah, I can do that. Let's go on a two-stop.",
            ctx,
            facts=facts,
        )
        self.assertIsNotNone(fast)
        self.assertEqual(fast.intent, "PIT_PLAN_CONFIRM")
        self.assertIn("switching", (fast.text or "").lower())


if __name__ == "__main__":
    unittest.main()