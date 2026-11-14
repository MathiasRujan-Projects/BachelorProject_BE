"""P6 proactive grounding and sim rounding (delta review)."""
from __future__ import annotations

import math
import os
import unittest
from unittest import mock

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_RADIO_PLANNER", "rules")

from telemetry.engineer_v2.contract import Dialogue, Fact, RaceFacts
from telemetry.engineer_v2.model_facts import ModelFacts
from telemetry.engineer_v2.p6_grounding import grounding_accepted, proactive_results_grounded
from telemetry.engineer_v2.p6_phrase import apply_proactive_llm_phrasing
from telemetry.engineer_v2.p6_render import format_sim_alternative_draft
from telemetry.engineer_v2.p6_tick import P6Candidate, run_p6_tick
from tests.test_engineer_v2_undercut_speech import _tool_rows, _undercut_session


def _sim_rows(loss: float) -> list[dict]:
    session = _undercut_session(alternative_loss_s=loss)
    return _tool_rows(session)


class SimRoundingTests(unittest.TestCase):
    def test_format_cases(self) -> None:
        self.assertIn("1 second", format_sim_alternative_draft(1.04) or "")
        self.assertIn("2.4 seconds", format_sim_alternative_draft(2.44) or "")
        self.assertIn("2.5 seconds", format_sim_alternative_draft(2.45) or "")
        faster = format_sim_alternative_draft(-1.0)
        self.assertIsNotNone(faster)
        assert faster is not None
        self.assertIn("1 second", faster)
        self.assertIn("faster", faster)
        self.assertIsNone(format_sim_alternative_draft(0.04))
        edge = format_sim_alternative_draft(1.000002)
        self.assertIsNotNone(edge)
        assert edge is not None
        self.assertIn("1 second", edge)

    def test_grounding_matches_rounded_tool_value(self) -> None:
        cases = [1.04, 2.44, 2.45, -1.0, 1.000002]
        for raw in cases:
            draft = format_sim_alternative_draft(raw)
            self.assertIsNotNone(draft)
            assert draft is not None
            rows = _sim_rows(raw)
            with self.subTest(raw=raw):
                self.assertTrue(
                    proactive_results_grounded(
                        draft,
                        rows,
                        detector_id="sim_alternative_loss",
                        facts={},
                    )
                )

    def test_zero_after_round_fails_closed(self) -> None:
        draft = format_sim_alternative_draft(0.04)
        self.assertIsNone(draft)


class CliffIntegerTests(unittest.TestCase):
    def test_rejects_non_integers(self) -> None:
        from telemetry.engineer_v2.p6_cliff import normalize_cliff_laps

        for bad in (1.04, 0.5, 2.5, 0, -1, True, False, math.nan, math.inf, -math.inf, "3"):
            with self.subTest(bad=bad):
                self.assertIsNone(normalize_cliff_laps(bad))

    def test_accepts_integer_like(self) -> None:
        from telemetry.engineer_v2.p6_cliff import normalize_cliff_laps

        self.assertEqual(normalize_cliff_laps(1), 1)
        self.assertEqual(normalize_cliff_laps(1.0), 1)
        self.assertEqual(normalize_cliff_laps(2.0), 2)


class RejectNeverSpeakInvariant(unittest.TestCase):
    def _facts(self) -> RaceFacts:
        return RaceFacts(
            session_uid="race-p6",
            decision_fresh=True,
            action="STAY_OUT",
            live_lap=Fact(18, "observed_udp", fresh=True, unit="laps"),
        )

    def test_sim_empty_rows_no_speech(self) -> None:
        facts = self._facts()
        cand = P6Candidate(
            "sim_alternative_loss",
            ("alternative_loss_s=2.4",),
            format_sim_alternative_draft(2.4) or "",
        )
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LLM": "1"}, clear=False):
            out = apply_proactive_llm_phrasing(cand, facts, tool_rows=[], fallback_draft=cand.spoken_candidate)
        self.assertEqual(out.spoken_text, "")
        self.assertTrue(out.dropped)

    def test_tick_invariant_rejected_grounding(self) -> None:
        facts = self._facts()
        rows = _sim_rows(1.04)
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_SHADOW": "1"}, clear=False):
            result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, shadow=True)
        assert result is not None
        guards = result.trace_record["guards"]
        if guards.get("grounding") == "rejected" or guards.get("phase5_text") == "rejected":
            self.assertEqual(result.spoken_text, "")
            self.assertFalse(result.published)
        elif guards.get("grounding") == "passed":
            self.assertTrue(result.spoken_text)
        else:
            self.assertFalse(grounding_accepted(guards) and result.spoken_text)

    def test_tick_invariant_all_paths(self) -> None:
        """guard != accepted ⇒ no spoken_text for proactive detectors."""
        facts = self._facts()
        env = {"F1_ENGINEER_V2_P6_SHADOW": "1"}
        scenarios = [
            ("sim_ok", _sim_rows(2.4), None, None),
            ("sim_bad_rows", [], None, None),
        ]
        for name, rows, model, patch_e0 in scenarios:
            with self.subTest(name=name):
                patches = {}
                if patch_e0 is not None:
                    patches["telemetry.engineer_v2.p6_tick.forecast_beats_naive_from_e0"] = patch_e0
                with mock.patch.dict(os.environ, env, clear=False):
                    for target, ret in patches.items():
                        with mock.patch(target, return_value=ret):
                            result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, shadow=True, model=model)
                    if not patches:
                        result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, shadow=True, model=model)
                if result is None:
                    continue
                g = result.trace_record.get("guards") or {}
                accepted = grounding_accepted(g)
                if not accepted:
                    self.assertEqual(result.spoken_text, "", msg=name)
                    self.assertFalse(result.published, msg=name)


if __name__ == "__main__":
    unittest.main()