"""P6-2 read-only tool registry and §3.2 orchestrator handlers."""
from __future__ import annotations

import ast
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.pop("F1_ENGINEER_V2_TOOLS", None)

from telemetry.engineer_v2.context import frame_inputs, load_mock_session
from telemetry.engineer_v2.tools_registry import (
    ALL_TOOL_NAMES,
    ToolSession,
    collect_all_tools,
    forecast_beats_naive_from_e0,
    forecast_outlook,
    invoke_tool,
    next_lap_predictions,
    predictions_beats_naive,
    tools_v2_enabled,
)

PACKAGE = Path(__file__).resolve().parents[1] / "telemetry" / "engineer_v2"
REGISTRY = PACKAGE / "tools_registry.py"


def _live_session(**brief_extra) -> ToolSession:
    frames = load_mock_session()["frames"]
    frame = next(f for f in frames if f.get("id") == "green_p6_gap_2_5")
    telemetry, brief, shadow = frame_inputs(frame)
    brief = dict(brief)
    brief.update(brief_extra)
    return ToolSession(snapshot=telemetry, brief=brief, shadow=shadow)


class ToolsFlagTests(unittest.TestCase):
    def test_tools_v2_enabled_defaults_off(self) -> None:
        env = os.environ.copy()
        env.pop("F1_ENGINEER_V2_TOOLS", None)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(tools_v2_enabled())
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_TOOLS": "0"}, clear=False):
            self.assertFalse(tools_v2_enabled())


class ToolEnvelopeTests(unittest.TestCase):
    def test_every_catalog_tool_exposes_basis_result_error(self) -> None:
        session = _live_session()
        seen = set()
        for report, _latency in collect_all_tools(session):
            seen.add(report.name)
            public = report.public()
            self.assertIn("basis", public)
            self.assertIsInstance(public["basis"], dict)
            self.assertIn("result", public)
            self.assertIsInstance(public["result"], dict)
            self.assertIn("error", public)
        self.assertEqual(seen, ALL_TOOL_NAMES)


class BeatsNaiveSplitTests(unittest.TestCase):
    def test_forecast_beats_naive_false_without_e0_artifact(self) -> None:
        session = _live_session(
            forecast={
                "available": True,
                "tyre_laps_to_cliff": 4,
                "wear_rate_pct": 2.0,
            }
        )
        report = forecast_outlook(session)
        self.assertFalse(report.result.get("beats_naive"))
        self.assertFalse(forecast_beats_naive_from_e0())

    def test_forecast_beats_naive_reads_e0_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "phase5_forecast_vs_persistence.json"
            path.write_text(
                json.dumps(
                    {
                        "schema": "phase5_forecast_vs_persistence_v1",
                        "beats_persistence": True,
                        "generated_at_utc": "2026-11-14T12:00:00Z",
                        "laps_evaluated": 250,
                        "phase5_model_version": "phase5_v2",
                        "data_version": "tests/replay/real",
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch(
                "telemetry.engineer_v2.tools_registry.e0_forecast_report_path",
                return_value=path,
            ):
                self.assertTrue(forecast_beats_naive_from_e0())
        session = _live_session(
            forecast={"available": True, "tyre_laps_to_cliff": 3, "wear_rate_pct": 1.5}
        )
        with mock.patch(
            "telemetry.engineer_v2.tools_registry.forecast_beats_naive_from_e0",
            return_value=True,
        ):
            report = forecast_outlook(session)
        self.assertTrue(report.result["beats_naive"])
        self.assertIn("E0", report.result["evaluation_note"])

    def test_next_lap_beats_naive_is_per_target_not_e0(self) -> None:
        session = _live_session(
            predictions={
                "model_name": "ridge",
                "next_lap_time_ms": 79000.0,
                "naive_next_lap_time_ms": 79500.0,
                "next_wear_delta": 0.8,
                "naive_next_wear_delta": 1.2,
                "next_fuel_kg": 1.4,
                "naive_next_fuel_kg": 1.6,
            }
        )
        report = next_lap_predictions(session)
        by_target = report.result["beats_naive_by_target"]
        self.assertEqual(by_target["lap_time"], True)
        self.assertEqual(by_target["wear"], True)
        self.assertEqual(by_target["fuel"], True)
        self.assertTrue(report.result["beats_naive"])

    def test_predictions_beats_naive_unit(self) -> None:
        split = predictions_beats_naive(
            {
                "next_lap_time_ms": 80000,
                "naive_next_lap_time_ms": 79000,
                "next_wear_delta": 2.0,
                "naive_next_wear_delta": 1.0,
            }
        )
        self.assertFalse(split["lap_time"])
        self.assertFalse(split["wear"])
        self.assertIsNone(split["fuel"])

    def test_next_lap_beats_naive_roll_up_requires_all_three(self) -> None:
        session = _live_session(
            predictions={
                "model_name": "ridge",
                "next_lap_time_ms": 79000.0,
                "naive_next_lap_time_ms": 79500.0,
                "next_wear_delta": 0.8,
                "naive_next_wear_delta": 1.2,
            }
        )
        report = next_lap_predictions(session)
        self.assertTrue(report.result["beats_naive_by_target"]["lap_time"])
        self.assertFalse(report.result["beats_naive"])


class WeatherSpeechBundleTests(unittest.TestCase):
    def test_live_udp_weather_int_snap_produces_clear_track_temp(self) -> None:
        session = _live_session()
        report, _ = invoke_tool(
            "weather_speech_bundle",
            session,
            {"question": "What's the weather?"},
        )
        self.assertTrue(report.available)
        spoken = (report.result.get("spoken") or "").lower()
        self.assertIn("clear", spoken)
        self.assertIn("forty-two", spoken)
        snap = report.result.get("snapshot") or {}
        self.assertEqual(snap.get("freshness_status"), "fresh")


class CounterfactualTests(unittest.TestCase):
    def test_missing_cost_basis_returns_insufficient_data_without_delta(self) -> None:
        session = _live_session()
        report, _ = invoke_tool("evaluate_stop_counterfactual", session, {"lap": 28})
        self.assertEqual(report.result.get("status"), "insufficient_data")
        self.assertIsNone(report.result.get("delta_s"))
        self.assertIn("published cost basis", " ".join(report.result.get("missing") or []))


class V1BridgeTests(unittest.TestCase):
    def test_bridge_question_receives_timeout_s(self) -> None:
        session = _live_session()
        with mock.patch("telemetry.engineer_v2.v1_bridge.bridge_question", return_value="ok") as bridge:
            invoke_tool("v1_bridge_answer", session, {"question": "gap?", "timeout_s": 0.75})
        bridge.assert_called_once()
        _args, kwargs = bridge.call_args
        self.assertEqual(kwargs.get("timeout_s"), 0.75)


class ReadOnlyConstraintTests(unittest.TestCase):
    def test_registry_source_does_not_call_decide_or_simulate(self) -> None:
        tree = ast.parse(REGISTRY.read_text(encoding="utf-8"))
        banned = {("pit_window", "decide"), ("strategy_sim", "simulate"), ("decision_engine", "decide")}
        found: list[str] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            owner = node.func.value
            if isinstance(owner, ast.Name) and (owner.id, node.func.attr) in banned:
                found.append(f"{owner.id}.{node.func.attr}")
        self.assertEqual(found, [])

    def test_invoke_does_not_call_restricted_apis_or_mutate_brief(self) -> None:
        import telemetry.decision_engine as decision_engine
        import telemetry.pit_window as pit_window
        import telemetry.prerace_strategy as prerace
        import telemetry.strategy_sim as strategy_sim

        session = _live_session()
        before = json.dumps(session.brief, sort_keys=True)

        def refuse(*_a, **_k):
            raise AssertionError("restricted API called")

        with mock.patch.object(pit_window, "decide", side_effect=refuse), mock.patch.object(
            strategy_sim, "simulate", side_effect=refuse
        ), mock.patch.object(decision_engine, "decide", side_effect=refuse), mock.patch.object(
            prerace, "search_plans", side_effect=refuse
        ):
            collect_all_tools(session)

        after = json.dumps(session.brief, sort_keys=True)
        self.assertEqual(before, after)
        self.assertEqual(session.brief.get("action"), "STAY_OUT")


if __name__ == "__main__":
    unittest.main()