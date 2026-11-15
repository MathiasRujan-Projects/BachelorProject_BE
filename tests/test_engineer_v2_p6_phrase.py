"""P6-7 structured proactive variant selection."""
from __future__ import annotations

import json
import os
import time
import unittest
from unittest import mock

from telemetry.engineer_v2.contract import Dialogue, Fact, RaceFacts
from telemetry.engineer_v2.conversation import guard_phase5_text
from telemetry.engineer_v2.llm import FakeLlm
from telemetry.engineer_v2.p6_phrase import apply_proactive_llm_phrasing, p6_llm_phrasing_enabled
from telemetry.engineer_v2.p6_render import (
    build_proactive_render_context,
    en_duration_word,
    format_sim_alternative_draft,
    it_duration_word,
    proactive_variant_ids,
    render_proactive_variant,
)
from telemetry.engineer_v2.p6_tick import P6Candidate, run_p6_tick
from telemetry.engineer_v2.p6_grounding import proactive_results_grounded
from tests.test_engineer_v2_undercut_speech import _tool_rows, _undercut_session


def _candidate(loss: float = 2.4) -> P6Candidate:
    text = format_sim_alternative_draft(loss) or ""
    return P6Candidate(
        "sim_alternative_loss",
        (f"alternative_loss_s={loss:g}", "sim_source=strategy_row"),
        text,
    )


def _facts(*, action: str = "STAY_OUT", fresh: bool = True) -> RaceFacts:
    return RaceFacts(
        session_uid="t",
        decision_fresh=fresh,
        action=action if fresh else None,
        live_lap=Fact(18, "observed_udp", fresh=True, unit="laps"),
    )


def _json_llm(payload: dict) -> FakeLlm:
    class Llm(FakeLlm):
        def choose_proactive_variant(self, *, variant_ids, detector_id="", timeout_s=None) -> str:
            del variant_ids, detector_id, timeout_s
            return json.dumps(payload)

    return Llm()


class P6PhraseTests(unittest.TestCase):
    def test_llm_flag_off_by_default(self) -> None:
        env = os.environ.copy()
        env.pop("F1_ENGINEER_V2_P6_LLM", None)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(p6_llm_phrasing_enabled())

    def test_passthrough_when_llm_disabled(self) -> None:
        cand = _candidate()
        out = apply_proactive_llm_phrasing(cand, _facts(), tool_rows=_tool_rows(_undercut_session()))
        self.assertEqual(out.spoken_text, cand.spoken_candidate)

    def test_invalid_json_falls_back_to_draft(self) -> None:
        class Llm(FakeLlm):
            def choose_proactive_variant(self, *, variant_ids, detector_id="", timeout_s=None) -> str:
                return "not json"

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(
                _candidate(),
                _facts(),
                tool_rows=_tool_rows(_undercut_session()),
                llm=Llm(),
            )
        self.assertEqual(out.spoken_text, _candidate().spoken_candidate)
        self.assertEqual(out.llm_calls[0].get("reason"), "invalid_json")

    def test_unknown_variant_id_falls_back(self) -> None:
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(
                _candidate(),
                _facts(),
                tool_rows=_tool_rows(_undercut_session()),
                llm=_json_llm(
                    {"decision": "keep", "variant_id": "missing", "priority": "normal", "reason": "x"}
                ),
            )
        self.assertEqual(out.spoken_text, _candidate().spoken_candidate)
        self.assertEqual(out.llm_calls[0].get("reason"), "unknown_variant_id")

    def test_extra_field_falls_back(self) -> None:
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(
                _candidate(),
                _facts(),
                tool_rows=_tool_rows(_undercut_session()),
                llm=_json_llm(
                    {
                        "decision": "keep",
                        "variant_id": "sim_alt_en_2",
                        "priority": "normal",
                        "reason": "ok",
                        "spoken": "hack",
                    }
                ),
            )
        self.assertEqual(out.llm_calls[0].get("reason"), "extra_field")

    def test_drop_decision(self) -> None:
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(
                _candidate(),
                _facts(),
                tool_rows=_tool_rows(_undercut_session()),
                llm=_json_llm(
                    {"decision": "drop", "variant_id": "0", "priority": "low", "reason": "not now"}
                ),
            )
        self.assertTrue(out.dropped)
        self.assertEqual(out.spoken_text, "")

    def test_keep_each_variant(self) -> None:
        rows = _tool_rows(_undercut_session())
        facts = _facts()
        cand = _candidate()
        for vid in proactive_variant_ids("sim_alternative_loss"):
            if vid == "0":
                continue
            env = {"F1_ENGINEER_V2_P6_LLM": "1"}
            if "_it_" in vid:
                env["F1_ENGINEER_V2_P6_LANGUAGE"] = "it"
            with self.subTest(variant=vid), mock.patch.dict(os.environ, env, clear=False):
                out = apply_proactive_llm_phrasing(
                    cand,
                    facts,
                    tool_rows=rows,
                    llm=_json_llm(
                        {"decision": "keep", "variant_id": vid, "priority": "normal", "reason": "test"}
                    ),
                )
                self.assertIn("2.4", out.spoken_text)
                self.assertTrue(out.grounding_passed)

    def test_empty_tool_rows_rejects_variant(self) -> None:
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(
                _candidate(),
                _facts(),
                tool_rows=(),
                llm=_json_llm(
                    {"decision": "keep", "variant_id": "sim_alt_en_2", "priority": "normal", "reason": "x"}
                ),
            )
        self.assertEqual(out.spoken_text, "")
        self.assertTrue(out.dropped)
        self.assertEqual(out.llm_calls[0].get("reason"), "empty_tool_rows")

    def test_empty_tool_rows_honors_valid_drop(self) -> None:
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}):
            out = apply_proactive_llm_phrasing(
                _candidate(),
                _facts(),
                tool_rows=(),
                llm=_json_llm(
                    {"decision": "drop", "variant_id": "0", "priority": "low", "reason": "no rows ok"}
                ),
            )
        self.assertTrue(out.dropped)
        self.assertEqual(out.spoken_text, "")
        self.assertTrue(out.llm_calls[0].get("dropped"))
        self.assertEqual(out.selection_reason, "no rows ok")

    def test_it_variants_noun_agreement(self) -> None:
        facts = _facts()
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LANGUAGE": "it"}):
            self._assert_it_variants_noun_agreement(facts)

    def _assert_it_variants_noun_agreement(self, facts: RaceFacts) -> None:
        for loss, expect in ((2.4, "più lenta"), (-1.0, "più veloce")):
            cand = _candidate(loss)
            ctx = build_proactive_render_context(
                detector_id=cand.detector_id,
                evidence=cand.evidence,
                spoken_candidate=cand.spoken_candidate,
                facts=facts,
            )
            assert ctx is not None
            it3 = render_proactive_variant("sim_alt_it_3", ctx)
            assert it3
            self.assertIn("Secondo il sim", it3)
            self.assertIn("l'alternativa è circa", it3)
            self.assertIn(expect, it3)
            it1 = render_proactive_variant("sim_alt_it_1", ctx)
            assert it1
            self.assertIn("più lento" if loss > 0 else "più veloce", it1)

    def test_singular_second_only_when_spoken_digit_is_one(self) -> None:
        self.assertEqual(en_duration_word(1.0), "second")
        self.assertEqual(it_duration_word(1.0), "secondo")
        self.assertEqual(en_duration_word(1.0000004), "second")
        self.assertEqual(it_duration_word(1.0000004), "secondo")
        self.assertEqual(en_duration_word(1.04), "seconds")
        self.assertIn("1 second", format_sim_alternative_draft(1.0))
        self.assertIn("1 second", format_sim_alternative_draft(-1.0))
        self.assertIn("1 second", format_sim_alternative_draft(1.0000004))
        self.assertIn("1 second", format_sim_alternative_draft(1.04))

    def test_singular_second_when_margin_is_one(self) -> None:
        session = _undercut_session(alternative_loss_s=1.0)
        rows = _tool_rows(session)
        facts = _facts()
        cand = _candidate(1.0)
        self.assertIn("1 second ", format_sim_alternative_draft(1.0))
        self.assertNotIn("seconds", format_sim_alternative_draft(1.0))
        ctx = build_proactive_render_context(
            detector_id=cand.detector_id,
            evidence=cand.evidence,
            spoken_candidate=cand.spoken_candidate,
            facts=facts,
        )
        assert ctx is not None
        en = render_proactive_variant("sim_alt_en_1", ctx)
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LANGUAGE": "it"}):
            it = render_proactive_variant("sim_alt_it_1", ctx)
        assert en and it
        self.assertIn("1 second slower", en)
        self.assertIn("1 secondo ", it)
        self.assertTrue(
            proactive_results_grounded(
                en,
                rows,
                detector_id="sim_alternative_loss",
                facts=facts.public(),
            )
        )
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LANGUAGE": "it"}):
            self.assertTrue(
                proactive_results_grounded(
                    it,
                    rows,
                    detector_id="sim_alternative_loss",
                    facts=facts.public(),
                )
            )

    def test_timeout_uses_draft(self) -> None:
        class SlowLlm(FakeLlm):
            def choose_proactive_variant(self, *, variant_ids, detector_id="", timeout_s=None) -> str:
                delay = float(timeout_s or 1.0) + 2.0
                time.sleep(delay)
                return "{}"

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1", "F1_ENGINEER_V2_LLM_TIMEOUT_S": "0.08"}):
            started = time.perf_counter()
            out = apply_proactive_llm_phrasing(_candidate(), _facts(), llm=SlowLlm(), tick_started=started)
            elapsed = time.perf_counter() - started
        self.assertEqual(out.spoken_text, _candidate().spoken_candidate)
        self.assertLess(elapsed, 0.25)
        self.assertEqual(out.llm_calls[0].get("reason"), "timeout")

    def test_all_variants_pass_guards_and_grounding(self) -> None:
        session = _undercut_session()
        rows = _tool_rows(session)
        allowed = RaceFacts(
            session_uid="t",
            decision_fresh=True,
            action="STAY_OUT",
            live_lap=Fact(18, "observed_udp", fresh=True, unit="laps"),
        ).public()
        cases = [
            ("STAY_OUT", True),
            ("BOX", True),
            ("STAY_OUT", False),
        ]
        cand = _candidate()
        for action, fresh in cases:
            facts = _facts(action=action, fresh=fresh)
            ctx = build_proactive_render_context(
                detector_id=cand.detector_id,
                evidence=cand.evidence,
                spoken_candidate=cand.spoken_candidate,
                facts=facts,
            )
            assert ctx is not None
            for vid in proactive_variant_ids("sim_alternative_loss"):
                env_extra = {"F1_ENGINEER_V2_P6_LANGUAGE": "it"} if "_it_" in vid else {}
                with mock.patch.dict(os.environ, env_extra, clear=False):
                    text = render_proactive_variant(vid, ctx)
                assert text
                with self.subTest(action=action, fresh=fresh, variant=vid):
                    self.assertTrue(
                        proactive_results_grounded(
                            text,
                            rows,
                            detector_id="sim_alternative_loss",
                            facts=allowed,
                        )
                    )
                    self.assertEqual(guard_phase5_text(text, facts), text)

    def test_tick_grounding_passed_on_sim_when_llm_flag_off(self) -> None:
        facts = _facts()
        rows = _tool_rows(_undercut_session())
        env = os.environ.copy()
        env.pop("F1_ENGINEER_V2_P6_LLM", None)
        with mock.patch.dict(os.environ, {**env, "F1_ENGINEER_V2_P6_SHADOW": "1"}, clear=True):
            result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, shadow=True)
        assert result is not None
        self.assertEqual(result.trace_record["guards"]["grounding"], "passed")

    def test_tick_records_proactive_llm_call(self) -> None:
        facts = _facts()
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