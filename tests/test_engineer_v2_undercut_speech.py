"""§5 undercut/overcut speakability gates."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.engineer_v2.tool_orchestrator import tool_results_grounded
from telemetry.engineer_v2.undercut_speech import (
    draft_undercut_line,
    sim_seconds_from_rows,
    undercut_speakable,
)


def _shadow_row(recommendation: str = "undercut_opportunity", *, traffic: bool = False) -> dict:
    return {
        "name": "shadow_strategy_evidence",
        "basis": {},
        "result": {
            "shadow_state": "ok",
            "recommendation": recommendation,
            "shadow_label": "NOT_A_PIT_CALL",
            "undercut_overcut": {"feasible": True, "recommendation": recommendation, "traffic_high": traffic},
        },
    }


def _sim_row(loss: float = 2.4) -> dict:
    return {
        "name": "strategy_alternatives",
        "basis": {},
        "result": {"alternative": "undercut", "alternative_loss_s": loss},
    }


class UndercutSpeechTests(unittest.TestCase):
    def test_sim_from_alternatives_or_counterfactual(self) -> None:
        rows = [
            _sim_row(1.8),
            {"name": "evaluate_stop_counterfactual", "basis": {}, "result": {"delta_s": 3.1}},
        ]
        self.assertEqual(sim_seconds_from_rows(rows), 1.8)
        self.assertEqual(sim_seconds_from_rows(rows[1:]), 3.1)

    def test_speakable_requires_shadow_sim_and_match(self) -> None:
        ok = undercut_speakable([_shadow_row(), _sim_row(2.4)])
        self.assertTrue(ok.speakable)
        self.assertEqual(ok.sim_loss_s, 2.4)
        line = draft_undercut_line(ok)
        self.assertIsNotNone(line)
        self.assertIn("2.4", line or "")
        self.assertIn("Not a pit call", line or "")
        self.assertIn("NOT_A_PIT_CALL", line or "")

    def test_rejects_without_sim_figure(self) -> None:
        verdict = undercut_speakable([_shadow_row()])
        self.assertFalse(verdict.speakable)
        self.assertEqual(verdict.reason, "sim_figure_missing")
        self.assertIsNone(draft_undercut_line(verdict))

    def test_rejects_stale_shadow(self) -> None:
        stale = _shadow_row()
        stale["result"]["shadow_state"] = "stale"
        self.assertFalse(undercut_speakable([stale, _sim_row()]).speakable)

    def test_overcut_mode(self) -> None:
        rows = [_shadow_row("overcut_opportunity"), _sim_row(1.1)]
        verdict = undercut_speakable(rows, overcut=True)
        self.assertTrue(verdict.speakable)
        self.assertIn("Overcut", draft_undercut_line(verdict, overcut=True) or "")

    def test_grounded_line_must_match_tool_numbers(self) -> None:
        rows = [_shadow_row(), _sim_row(2.4)]
        line = draft_undercut_line(undercut_speakable(rows))
        self.assertTrue(tool_results_grounded(line or "", rows))
        bad = (line or "").replace("2.4", "9.9")
        self.assertFalse(tool_results_grounded(bad, rows))


if __name__ == "__main__":
    unittest.main()