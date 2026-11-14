"""P6-7 proactive LLM phrasing (drop/phrase only)."""
from __future__ import annotations

import os
import time
import unittest
from unittest import mock

from telemetry.engineer_v2.contract import Dialogue, RaceFacts
from telemetry.engineer_v2.llm import FakeLlm
from telemetry.engineer_v2.p6_phrase import apply_proactive_llm_phrasing, p6_llm_phrasing_enabled
from telemetry.engineer_v2.p6_tick import run_p6_tick
from tests.test_engineer_v2_undercut_speech import _tool_rows, _undercut_session


class P6PhraseTests(unittest.TestCase):
    def test_llm_flag_off_by_default(self) -> None:
        env = os.environ.copy()
        env.pop("F1_ENGINEER_V2_P6_LLM", None)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(p6_llm_phrasing_enabled())

    def test_passthrough_when_llm_disabled(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        out = apply_proactive_llm_phrasing("Gap is 2.4 seconds.", facts)
        self.assertEqual(out.spoken_text, "Gap is 2.4 seconds.")
        self.assertFalse(out.dropped)

    def test_rejects_faster_to_slower_flip(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = _tool_rows(_undercut_session())

        class FlipLlm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                return "About 2.4 seconds slower on the sim."

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            draft = "Alternative plan is about 2.4 seconds faster on the sim."
            out = apply_proactive_llm_phrasing(draft, facts, tool_rows=rows, llm=FlipLlm())
        self.assertEqual(out.spoken_text, draft)
        self.assertFalse(out.grounding_passed)

    def test_rejects_wrong_duration_number(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = [{"name": "t", "basis": {}, "result": {"loss_s": 18.0}}]

        class WrongNumberLlm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                return "About 18 seconds slower in the sim."

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            draft = "Alternative plan is about 2.4 seconds slower on the sim."
            out = apply_proactive_llm_phrasing(draft, facts, tool_rows=rows, llm=WrongNumberLlm())
        self.assertEqual(out.spoken_text, draft)

    def test_accepts_grounded_paraphrase(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = _tool_rows(_undercut_session())

        class RephraseLlm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                return "The other plan is about 2.4 seconds slower on the sim."

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            draft = "Alternative plan is about 2.4 seconds slower on the sim."
            out = apply_proactive_llm_phrasing(draft, facts, tool_rows=rows, llm=RephraseLlm())
        self.assertTrue(out.grounding_passed)
        self.assertTrue(out.used_phrasing)
        self.assertNotEqual(out.spoken_text, draft)

    def test_timeout_keeps_draft(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")

        class SlowLlm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                delay = float(timeout_s or 1.0) + 0.05
                time.sleep(delay)
                return "Will not be used."

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1", "F1_ENGINEER_V2_LLM_TIMEOUT_S": "0.05"}):
            draft = "Alternative plan is about 2.4 seconds slower on the sim."
            out = apply_proactive_llm_phrasing(draft, facts, llm=SlowLlm())
        self.assertEqual(out.spoken_text, draft)

    def test_drop_when_llm_returns_drop_token(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")

        class DropLlm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                return "__P6_DROP__"

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing("Gap is 2.4 seconds.", facts, llm=DropLlm())
        self.assertTrue(out.dropped)
        self.assertEqual(out.spoken_text, "")

    def test_tick_grounding_n_a_when_flag_off(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = _tool_rows(_undercut_session())
        env = os.environ.copy()
        env.pop("F1_ENGINEER_V2_P6_LLM", None)
        with mock.patch.dict(os.environ, {**env, "F1_ENGINEER_V2_P6_SHADOW": "1"}, clear=True):
            result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, shadow=True)
        assert result is not None
        self.assertEqual(result.trace_record["guards"]["grounding"], "n/a")

    def test_tick_records_proactive_llm_call(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = _tool_rows(_undercut_session())
        with mock.patch.dict(
            os.environ,
            {"F1_ENGINEER_V2_P6_SHADOW": "1", "F1_ENGINEER_V2_P6_LLM": "1"},
        ):
            result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, shadow=True)
        assert result is not None
        self.assertEqual(result.trace_record["llm_calls"][0]["role"], "proactive_phrase")


if __name__ == "__main__":
    unittest.main()