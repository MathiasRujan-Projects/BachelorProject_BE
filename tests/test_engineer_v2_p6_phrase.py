"""P6-7 proactive LLM phrasing (drop/phrase only)."""
from __future__ import annotations

import os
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

    def test_drop_when_llm_returns_drop_token(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")

        class DropLlm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts) -> str:
                return "__P6_DROP__"

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing("Gap is 2.4 seconds.", facts, llm=DropLlm())
        self.assertTrue(out.dropped)
        self.assertEqual(out.spoken_text, "")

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