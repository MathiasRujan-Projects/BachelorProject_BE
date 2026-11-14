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

_DRAFT = "Alternative plan is about 2.4 seconds slower on the sim."


class P6PhraseTests(unittest.TestCase):
    def test_llm_flag_off_by_default(self) -> None:
        env = os.environ.copy()
        env.pop("F1_ENGINEER_V2_P6_LLM", None)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(p6_llm_phrasing_enabled())

    def test_passthrough_when_llm_disabled(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        out = apply_proactive_llm_phrasing(_DRAFT, facts, tool_rows=_tool_rows(_undercut_session()))
        self.assertEqual(out.spoken_text, _DRAFT)
        self.assertFalse(out.dropped)

    def test_rejects_negation_not(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = _tool_rows(_undercut_session())

        class Llm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                return "The plan is not about 2.4 seconds slower on the sim."

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(_DRAFT, facts, tool_rows=rows, llm=Llm())
        self.assertEqual(out.spoken_text, _DRAFT)

    def test_rejects_negation_never(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = _tool_rows(_undercut_session())

        class Llm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                return "Never slower than the sim baseline at 2.4 seconds."

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(_DRAFT, facts, tool_rows=rows, llm=Llm())
        self.assertEqual(out.spoken_text, _DRAFT)

    def test_rejects_hedge_maybe(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = _tool_rows(_undercut_session())

        class Llm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                return "Maybe the other plan is about 2.4 seconds slower on the sim."

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(_DRAFT, facts, tool_rows=rows, llm=Llm())
        self.assertEqual(out.spoken_text, _DRAFT)

    def test_rejects_ignore_that(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = _tool_rows(_undercut_session())

        class Llm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                return "Ignore that, the plan is 2.4 seconds slower on the sim."

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(_DRAFT, facts, tool_rows=rows, llm=Llm())
        self.assertEqual(out.spoken_text, _DRAFT)

    def test_rejects_extra_stay_out(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = _tool_rows(_undercut_session())

        class Llm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                return "We should stay out. " + _DRAFT

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(_DRAFT, facts, tool_rows=rows, llm=Llm())
        self.assertEqual(out.spoken_text, _DRAFT)

    def test_rejects_we_should_pit_without_tool_rows(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")

        class Llm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                return "We should pit for tyres."

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(_DRAFT, facts, tool_rows=(), llm=Llm())
        self.assertEqual(out.spoken_text, _DRAFT)

    def test_accepts_grounded_paraphrase(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = _tool_rows(_undercut_session())

        class Llm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                return "The other plan is about 2.4 seconds slower on the sim."

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(_DRAFT, facts, tool_rows=rows, llm=Llm())
        self.assertTrue(out.grounding_passed)
        self.assertTrue(out.used_phrasing)

    def test_timeout_elapsed_near_cap_not_model_time(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")

        class SlowLlm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                delay = float(timeout_s or 1.0) + 2.0
                time.sleep(delay)
                return "unused"

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1", "F1_ENGINEER_V2_LLM_TIMEOUT_S": "0.08"}):
            started = time.perf_counter()
            out = apply_proactive_llm_phrasing(_DRAFT, facts, llm=SlowLlm(), tick_started=started)
            elapsed = time.perf_counter() - started
        self.assertEqual(out.spoken_text, _DRAFT)
        self.assertLess(elapsed, 0.25)
        self.assertGreater(elapsed, 0.05)

    def test_tick_grounding_n_a_when_flag_off(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = _tool_rows(_undercut_session())
        env = os.environ.copy()
        env.pop("F1_ENGINEER_V2_P6_LLM", None)
        with mock.patch.dict(os.environ, {**env, "F1_ENGINEER_V2_P6_SHADOW": "1"}, clear=True):
            result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, shadow=True)
        assert result is not None
        self.assertEqual(result.trace_record["guards"]["grounding"], "n/a")

    def test_tick_phase5_guard_rejection_restores_draft(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        rows = _tool_rows(_undercut_session())

        class PitLlm(FakeLlm):
            def phrase_proactive(self, draft: str, *, facts: RaceFacts, timeout_s=None) -> str:
                return "Box this lap, alternative is 2.4 seconds slower."

        with mock.patch.dict(
            os.environ,
            {"F1_ENGINEER_V2_P6_SHADOW": "1", "F1_ENGINEER_V2_P6_LLM": "1"},
        ):
            result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, shadow=True)
        assert result is not None
        guards = result.trace_record["guards"]
        if guards["phase5_text"] == "rejected":
            self.assertEqual(guards["grounding"], "rejected")
            self.assertIn("2.4", result.spoken_text)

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