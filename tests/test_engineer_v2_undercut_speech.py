"""§5 undercut/overcut speakability gates (P6-5)."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.conversation import guard_phase5_text
from telemetry.engineer_v2.trace import validate_trace_record
from telemetry.engineer_v2.undercut_speech import (
    build_undercut_trace_record,
    draft_undercut_line,
    sim_seconds_from_rows,
    traffic_high_from_shadow,
    undercut_speakable,
)
from telemetry.voice_talkback.context import RaceContext
from telemetry.voice_talkback.v2.tools import shadow_strategy_evidence


def _ctx(**kwargs) -> RaceContext:
    defaults = {
        "session_uid": "test-session-1",
        "live_lap": 10,
        "completed_lap": 9,
        "shadow_state": "ok",
    }
    defaults.update(kwargs)
    return RaceContext(**defaults)


def _fresh_basis() -> dict:
    return {"decision_fresh": True, "session_uid": "2700679692537707", "completed_lap": 18}


def _shadow_trace_row(
    recommendation: str = "undercut_opportunity",
    *,
    traffic: bool = False,
    rejoin_risk: str | None = None,
    candidates: list | None = None,
) -> dict:
    kinds = list(candidates or [])
    if rejoin_risk:
        kinds.append(rejoin_risk)
    return {
        "name": "shadow_strategy_evidence",
        "args": {},
        "latency_ms": 1.2,
        "available": True,
        "basis": _fresh_basis(),
        "error": None,
        "result": {
            "shadow_state": "ok",
            "recommendation": recommendation,
            "shadow_label": "NOT_A_PIT_CALL",
            "undercut_overcut": {
                "feasible": True,
                "recommendation": recommendation,
                "traffic_high": traffic,
                "candidate_traffic_risks": kinds,
            },
            "rejoin": {"status": "ok", "traffic_risk": rejoin_risk},
        },
    }


def _sim_row(loss: float, alternative: str = "undercut") -> dict:
    return {
        "name": "strategy_alternatives",
        "args": {},
        "latency_ms": 0.1,
        "available": True,
        "basis": _fresh_basis(),
        "error": None,
        "result": {"alternative": alternative, "alternative_loss_s": loss},
    }


def _counterfactual_row(delta: float, *, status: str = "ok", fresh: bool = True) -> dict:
    return {
        "name": "evaluate_stop_counterfactual",
        "args": {"lap": 20},
        "latency_ms": 2.0,
        "available": True,
        "basis": {**_fresh_basis(), "decision_fresh": fresh},
        "error": None,
        "result": {"status": status, "delta_s": delta},
    }


class SimFigureGateTests(unittest.TestCase):
    def test_requires_fresh_available_alternative_match(self) -> None:
        rows = [_sim_row(2.4, "undercut"), _sim_row(9.0, "two_stop")]
        value, source = sim_seconds_from_rows(rows, overcut=False)
        self.assertEqual(value, 2.4)
        self.assertEqual(source, "strategy_alternatives")

    def test_rejects_bool_and_stale_and_mismatch(self) -> None:
        bad = _sim_row(1.0, "undercut")
        bad["result"]["alternative_loss_s"] = True
        self.assertEqual(sim_seconds_from_rows([bad])[0], None)
        stale = _sim_row(1.0, "undercut")
        stale["basis"]["decision_fresh"] = False
        self.assertEqual(sim_seconds_from_rows([stale])[0], None)
        wrong_plan = _sim_row(2.0, "hold")
        self.assertEqual(sim_seconds_from_rows([wrong_plan])[1], "alternative_mismatch")

    def test_counterfactual_requires_ok_status(self) -> None:
        rows = [_counterfactual_row(2.1)]
        value, source = sim_seconds_from_rows(rows)
        self.assertEqual((value, source), (2.1, "evaluate_stop_counterfactual"))
        bad = _counterfactual_row(2.0, status="insufficient_data")
        self.assertEqual(sim_seconds_from_rows([bad])[1], "counterfactual_status")


class ShadowTrafficTests(unittest.TestCase):
    def test_shadow_tool_uses_candidate_and_rejoin_traffic(self) -> None:
        ctx = _ctx(
            shadow_strategy={
                "recommendation": "undercut_opportunity",
                "feasible": True,
                "candidates": [{"traffic_risk": "pit_train"}],
            },
            shadow_rejoin={"status": "ok", "traffic_risk": "clean_air"},
        )
        report = shadow_strategy_evidence(ctx)
        self.assertTrue(report.result["undercut_overcut"]["traffic_high"])
        self.assertIn("pit_train", report.result["undercut_overcut"]["candidate_traffic_risks"])
        self.assertEqual(report.result["rejoin"]["traffic_risk"], "clean_air")

    def test_traffic_high_from_realistic_row(self) -> None:
        row = _shadow_trace_row(recommendation="undercut_opportunity", rejoin_risk="pit_train")
        self.assertTrue(traffic_high_from_shadow(row["result"]))


class DraftAndGuardTests(unittest.TestCase):
    def _rows(self) -> list[dict]:
        return [_shadow_trace_row(), _sim_row(2.4)]

    def test_draft_quotes_phase5_and_passes_fresh_stay_out(self) -> None:
        facts = RaceFacts(decision_fresh=True, action="STAY_OUT", reason="in_or_before_window")
        verdict = undercut_speakable(self._rows())
        out = draft_undercut_line(verdict, facts, self._rows(), driver_text="Undercut?", lap=18)
        self.assertIsNotNone(out)
        assert out is not None
        self.assertTrue(out.grounding_ok)
        self.assertIn("stay out", out.text)
        self.assertIn("2.4", out.text)
        self.assertEqual(guard_phase5_text(out.text, facts), out.text)
        self.assertEqual(out.phase5_guard, "allowed")

    def test_fresh_box_passes_guard(self) -> None:
        facts = RaceFacts(decision_fresh=True, action="BOX", reason="mandatory")
        verdict = undercut_speakable(self._rows())
        out = draft_undercut_line(verdict, facts, self._rows())
        self.assertIsNotNone(out and out.grounding_ok)

    def test_stale_brief_passes_without_pit_advice(self) -> None:
        facts = RaceFacts(decision_fresh=False, action="STAY_OUT")
        verdict = undercut_speakable(self._rows())
        out = draft_undercut_line(verdict, facts, self._rows())
        self.assertIsNotNone(out)
        assert out is not None
        self.assertIn("strategy brief is not current", out.text.lower())
        self.assertTrue(out.grounding_ok)
        self.assertEqual(guard_phase5_text(out.text, facts), out.text)

    def test_overcut_mode(self) -> None:
        rows = [_shadow_trace_row("overcut_opportunity"), _sim_row(1.1, "overcut")]
        facts = RaceFacts(decision_fresh=True, action="STAY_OUT")
        verdict = undercut_speakable(rows, overcut=True)
        out = draft_undercut_line(verdict, facts, rows, overcut=True)
        self.assertIsNotNone(out)
        assert out is not None
        self.assertIn("Overcut", out.text)


class UndercutTraceTests(unittest.TestCase):
    def test_trace_row_matches_schema(self) -> None:
        facts = RaceFacts(decision_fresh=True, action="STAY_OUT")
        rows = [_shadow_trace_row(), _sim_row(2.4)]
        verdict = undercut_speakable(rows)
        out = draft_undercut_line(verdict, facts, rows, driver_text="Undercut?", lap=18)
        self.assertIsNotNone(out)
        assert out is not None
        self.assertFalse(validate_trace_record(out.trace_record))
        self.assertEqual(out.trace_record["phase5_action"]["action"], "STAY_OUT")
        self.assertEqual(len(out.trace_record["tools_called"]), 2)
        self.assertEqual(out.trace_record["guards"]["grounding"], "passed")
        self.assertEqual(out.trace_record["predicted_outcomes"][0]["delta_race_time_s"], 2.4)


if __name__ == "__main__":
    unittest.main()