"""§5 undercut/overcut speakability gates (P6-5)."""
from __future__ import annotations

import os
import unittest
from datetime import datetime, timezone

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_RADIO_PLANNER", "rules")

from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs, load_mock_session, _prepare_brief
from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.conversation import guard_phase5_text
from telemetry.engineer_v2.tool_orchestrator import tool_results_grounded
from telemetry.engineer_v2.tools_registry import ToolSession, invoke_tool, tool_report_for_trace
from telemetry.engineer_v2.trace import validate_trace_record
from telemetry.engineer_v2.undercut_speech import (
    draft_undercut_line,
    sim_seconds_from_rows,
    traffic_high_from_shadow,
    undercut_speakable,
)
def _cost_basis() -> dict:
    return {
        "lap": 18,
        "total_laps": 66,
        "anchor_ms": 90000.0,
        "anchor_age": 8.0,
        "tyre_age_at_start": 10.0,
        "slope_ms_per_lap": 80.0,
        "wear_end_pct": 25.0,
        "wear_rate_pct": 1.5,
        "current_compound": 17,
        "pit_loss_ms": 20000.0,
        "pit_loss_source": "circuit",
        "min_stint_laps": 3,
        "compound_rule": "compound_change_not_required",
        "model_version": "phase5_v2",
        "models": {"17": {"fresh_ms": 88000.0, "slope_ms": 40.0, "wear_rate_pct": 1.2}},
        "tyre_labels": {"17": "mediums"},
        "damage_unrepaired_ms": 0.0,
        "damage_repaired_ms": 0.0,
        "repair_ms": 0.0,
    }


def _undercut_session(
    *,
    plan: str = "lap 35 C4",
    alternative: str = "lap 32 C4",
    alternative_loss_s: float = 2.4,
    recommendation: str = "undercut_opportunity",
    traffic_risk: str = "clean_air",
) -> ToolSession:
    frames = load_mock_session()["frames"]
    frame = next(f for f in frames if f.get("id") == "green_p6_gap_2_5")
    telemetry, brief, _shadow = frame_inputs(frame)
    brief = dict(brief)
    strategy = dict(brief.get("strategy") or {})
    strategy.update(
        {
            "available": True,
            "plan": plan,
            "alternative": alternative,
            "alternative_loss_s": alternative_loss_s,
            "target_lap": 35,
            "total_laps": 66,
            "cost_basis": _cost_basis(),
            "recommended_tyre": "mediums",
            "pit_window": {"first_lap": 30, "last_lap": 40},
        }
    )
    brief["strategy"] = strategy
    brief["action"] = "STAY_OUT"
    brief["radio_action"] = "STAY_OUT"
    brief = _prepare_brief(brief, datetime.now(timezone.utc))
    shadow = {
        "session_uid": brief.get("session_uid"),
        "completed_lap": brief.get("lap"),
        "strategy": {"recommendation": recommendation, "feasible": True},
        "rejoin": {"status": "ok", "traffic_risk": traffic_risk},
    }
    return ToolSession(snapshot=telemetry, brief=brief, shadow=shadow)


def _tool_rows(session: ToolSession, *, eval_lap: int = 32) -> list[dict]:
    rows: list[dict] = []
    for name, args in (
        ("shadow_strategy_evidence", {}),
        ("strategy_alternatives", {}),
        ("evaluate_stop_counterfactual", {"lap": eval_lap}),
    ):
        report, latency_ms = invoke_tool(name, session, args)
        rows.append(tool_report_for_trace(report, args=args, latency_ms=latency_ms))
    return rows


def _race_facts(session: ToolSession) -> RaceFacts:
    return RaceContextBuilder().build(session.snapshot, session.brief, session.shadow)


class SimFigureGateTests(unittest.TestCase):
    def test_plan_pit_laps_gate_undercut_alternative(self) -> None:
        session = _undercut_session(plan="lap 35 C4", alternative="lap 32 C4")
        rows = _tool_rows(session)
        value, source = sim_seconds_from_rows(rows, overcut=False)
        self.assertEqual(source, "strategy_alternatives")
        self.assertAlmostEqual(value, 2.4)

    def test_later_alternative_rejects_undercut(self) -> None:
        session = _undercut_session(plan="lap 30 C4", alternative="lap 35 C4")
        rows = _tool_rows(session, eval_lap=35)
        value, source = sim_seconds_from_rows(rows, overcut=False)
        self.assertIsNone(value)
        self.assertEqual(source, "direction_mismatch")
        self.assertFalse(undercut_speakable(rows).speakable)

    def test_plan_no_stop_rejects(self) -> None:
        session = _undercut_session(plan="no stop", alternative="lap 32 C4")
        rows = _tool_rows(session)
        self.assertEqual(sim_seconds_from_rows(rows)[1], "direction_unknown")
        self.assertFalse(undercut_speakable(rows).speakable)

    def test_lap35_glued_text(self) -> None:
        session = _undercut_session(plan="lap35 C4", alternative="lap32 C4")
        rows = _tool_rows(session)
        self.assertEqual(sim_seconds_from_rows(rows)[1], "strategy_alternatives")

    def test_two_stop_second_lap_undercut_not_overcut(self) -> None:
        session = _undercut_session(
            plan="lap 32 C4, lap 51 C4",
            alternative="lap 32 C4, lap 48 C4",
        )
        rows = _tool_rows(session)
        self.assertEqual(sim_seconds_from_rows(rows, overcut=False)[1], "strategy_alternatives")
        self.assertEqual(sim_seconds_from_rows(rows, overcut=True)[1], "direction_mismatch")

    def test_stale_alternative_row_uses_counterfactual(self) -> None:
        session = _undercut_session()
        rows = _tool_rows(session)
        for row in rows:
            if row["name"] == "strategy_alternatives":
                row["basis"]["decision_fresh"] = False
        value, source = sim_seconds_from_rows(rows)
        alt = next(r for r in rows if r["name"] == "strategy_alternatives")
        cf = next(r for r in rows if r["name"] == "evaluate_stop_counterfactual")
        if cf["available"] and cf["result"].get("status") == "evaluated":
            self.assertEqual(source, "evaluate_stop_counterfactual")
        else:
            self.assertIsNone(value)

    def test_counterfactual_accepts_evaluated_rejects_conditional(self) -> None:
        session = _undercut_session()
        rows = _tool_rows(session)
        cf = next(r for r in rows if r["name"] == "evaluate_stop_counterfactual")
        self.assertEqual(cf["result"].get("status"), "evaluated")
        value, source = sim_seconds_from_rows([cf])
        self.assertEqual(source, "evaluate_stop_counterfactual")
        self.assertIsNotNone(value)
        cf["result"]["status"] = "conditional"
        self.assertEqual(sim_seconds_from_rows([cf])[1], "counterfactual_status")

    def test_counterfactual_wrong_mode_rejects(self) -> None:
        session = _undercut_session()
        rows = _tool_rows(session, eval_lap=40)
        cf = next(r for r in rows if r["name"] == "evaluate_stop_counterfactual")
        self.assertEqual(sim_seconds_from_rows([cf], overcut=False)[1], "direction_mismatch")

    def test_overcut_plan_direction(self) -> None:
        session = _undercut_session(
            plan="lap 30 C4",
            alternative="lap 35 C4",
            alternative_loss_s=1.1,
            recommendation="overcut_opportunity",
        )
        rows = _tool_rows(session, eval_lap=35)
        value, source = sim_seconds_from_rows(rows, overcut=True)
        self.assertEqual(source, "strategy_alternatives")
        self.assertAlmostEqual(value, 1.1)


class ShadowTrafficTests(unittest.TestCase):
    def test_shadow_tool_uses_candidate_and_rejoin_traffic(self) -> None:
        session = _undercut_session(traffic_risk="clean_air")
        session.shadow = {
            **(session.shadow or {}),
            "strategy": {
                "recommendation": "undercut_opportunity",
                "feasible": True,
                "candidates": [{"traffic_risk": "pit_train"}],
            },
        }
        report, _ = invoke_tool("shadow_strategy_evidence", session)
        result = report.result
        block = result["undercut_overcut"]
        self.assertTrue(block["traffic_high"])
        self.assertIn("pit_train", block["candidate_traffic_risks"])

    def test_traffic_high_from_realistic_row(self) -> None:
        session = _undercut_session(traffic_risk="pit_train")
        report, _ = invoke_tool("shadow_strategy_evidence", session)
        self.assertTrue(traffic_high_from_shadow(report.result))


class DraftAndGuardTests(unittest.TestCase):
    def test_end_to_end_speakable_brief(self) -> None:
        session = _undercut_session()
        rows = _tool_rows(session)
        facts = _race_facts(session)
        self.assertEqual(facts.action, "STAY_OUT")
        self.assertEqual(facts.target_lap, 35)
        verdict = undercut_speakable(rows)
        self.assertTrue(verdict.speakable)
        out = draft_undercut_line(
            verdict,
            facts,
            rows,
            driver_text="Is there an undercut chance?",
            session_uid=str(facts.session_uid or ""),
            lap=18,
        )
        self.assertIsNotNone(out)
        assert out is not None
        self.assertTrue(out.grounding_ok)
        self.assertIn("Current call: stay out.", out.text)
        self.assertIn("2.4", out.text)
        self.assertEqual(guard_phase5_text(out.text, facts), out.text)
        self.assertTrue(tool_results_grounded(out.text, rows, facts=facts.public()))

    def test_fresh_box_passes_guard(self) -> None:
        session = _undercut_session()
        session.brief["action"] = "BOX"
        session.brief["radio_action"] = "BOX"
        strategy = dict(session.brief.get("strategy") or {})
        strategy["call"] = "BOX"
        session.brief["strategy"] = strategy
        rows = _tool_rows(session)
        facts = _race_facts(session)
        verdict = undercut_speakable(rows)
        out = draft_undercut_line(verdict, facts, rows)
        self.assertIsNotNone(out and out.grounding_ok)
        assert out is not None
        self.assertIn("Current call: box.", out.text)

    def test_stale_brief_blocks_sim_gate(self) -> None:
        session = _undercut_session()
        session.brief = _prepare_brief({**session.brief, "updated_utc": "stale"}, datetime.now(timezone.utc))
        rows = _tool_rows(session)
        facts = _race_facts(session)
        self.assertFalse(facts.decision_fresh)
        verdict = undercut_speakable(rows)
        self.assertFalse(verdict.speakable)
        self.assertIn(verdict.reason, ("sim_figure_missing", "counterfactual_status"))

    def test_stale_facts_wording_when_sim_present(self) -> None:
        session = _undercut_session()
        rows = _tool_rows(session)
        facts = _race_facts(session)
        facts.decision_fresh = False
        verdict = undercut_speakable(rows)
        out = draft_undercut_line(verdict, facts, rows)
        self.assertIsNotNone(out)
        assert out is not None
        self.assertIn("strategy brief is not current", out.text.lower())
        self.assertTrue(out.grounding_ok)

    def test_overcut_mode(self) -> None:
        session = _undercut_session(
            plan="lap 30 C4",
            alternative="lap 35 C4",
            alternative_loss_s=1.1,
            recommendation="overcut_opportunity",
        )
        rows = _tool_rows(session, eval_lap=35)
        facts = _race_facts(session)
        verdict = undercut_speakable(rows, overcut=True)
        out = draft_undercut_line(verdict, facts, rows, overcut=True)
        self.assertIsNotNone(out)
        assert out is not None
        self.assertIn("Overcut", out.text)


class UndercutTraceTests(unittest.TestCase):
    def test_trace_row_matches_schema(self) -> None:
        session = _undercut_session()
        rows = _tool_rows(session)
        facts = _race_facts(session)
        verdict = undercut_speakable(rows)
        out = draft_undercut_line(verdict, facts, rows, driver_text="Undercut?", lap=18)
        self.assertIsNotNone(out)
        assert out is not None
        self.assertFalse(validate_trace_record(out.trace_record))
        self.assertEqual(out.trace_record["phase5_action"]["target_lap"], 35)
        self.assertEqual(out.trace_record["candidates"], [])
        self.assertEqual(out.trace_record["guards"]["grounding"], "passed")
        self.assertEqual(out.trace_record["predicted_outcomes"][0]["delta_race_time_s"], 2.4)


if __name__ == "__main__":
    unittest.main()