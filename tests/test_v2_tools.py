"""Tests for Phase 8 shadow and Phase 10 prerace tool adapters."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from telemetry.voice_talkback.context import RaceContext
from telemetry.voice_talkback.v2.tools import (
    prerace_strategy_snapshot,
    shadow_strategy_evidence,
)


def _ctx(**kwargs) -> RaceContext:
    defaults = {
        "session_uid": "test-session-1",
        "live_lap": 10,
        "completed_lap": 9,
        "shadow_state": "missing",
    }
    defaults.update(kwargs)
    return RaceContext(**defaults)


class ShadowStrategyEvidenceTests(unittest.TestCase):
    """Phase 8 shadow strategy adapter tests."""

    def test_missing_shadow_returns_unavailable(self) -> None:
        ctx = _ctx(shadow_state="missing")
        report = shadow_strategy_evidence(ctx)
        self.assertEqual(report.name, "shadow_strategy_evidence")
        self.assertFalse(report.available)
        self.assertEqual(report.source, "missing")
        self.assertIn("shadow file is missing", report.error or "")

    def test_stale_shadow_returns_unavailable(self) -> None:
        ctx = _ctx(shadow_state="stale")
        report = shadow_strategy_evidence(ctx)
        self.assertFalse(report.available)
        self.assertEqual(report.source, "stale")
        self.assertIn("shadow file is stale", report.error or "")

    def test_other_session_shadow_returns_unavailable(self) -> None:
        ctx = _ctx(shadow_state="other_session")
        report = shadow_strategy_evidence(ctx)
        self.assertFalse(report.available)
        self.assertEqual(report.source, "other_session")
        self.assertIn("shadow file is other_session", report.error or "")

    def test_valid_shadow_strategy_returns_labeled_evidence(self) -> None:
        ctx = _ctx(
            shadow_state="ok",
            shadow_strategy={
                "recommendation": "undercut_opportunity",
                "feasible": True,
                "traffic_high": False,
            },
        )
        report = shadow_strategy_evidence(ctx)
        self.assertTrue(report.available)
        self.assertEqual(report.source, "phase8_shadow")
        self.assertIsNone(report.error)
        self.assertEqual(report.result["shadow_label"], "NOT_A_PIT_CALL")
        self.assertEqual(report.result["shadow_state"], "ok")
        self.assertEqual(report.result["recommendation"], "undercut_opportunity")
        undercut = report.result["undercut_overcut"]
        self.assertIsNotNone(undercut)
        self.assertTrue(undercut["feasible"])
        self.assertFalse(undercut["traffic_high"])

    def test_valid_shadow_rejoin_returns_labeled_evidence(self) -> None:
        ctx = _ctx(
            shadow_state="ok",
            shadow_rejoin={
                "status": "ok",
                "predicted_rejoin_position": 5,
                "evidence_quality": "measured_gaps",
                "pit_loss_reliability": "measured",
            },
        )
        report = shadow_strategy_evidence(ctx)
        self.assertTrue(report.available)
        self.assertEqual(report.source, "phase8_shadow")
        self.assertEqual(report.result["shadow_label"], "NOT_A_PIT_CALL")
        rejoin = report.result["rejoin"]
        self.assertIsNotNone(rejoin)
        self.assertEqual(rejoin["status"], "ok")
        self.assertEqual(rejoin["predicted_rejoin_position"], 5)
        self.assertEqual(rejoin["evidence_quality"], "measured_gaps")

    def test_both_shadow_strategy_and_rejoin_available(self) -> None:
        ctx = _ctx(
            shadow_state="ok",
            shadow_strategy={"recommendation": "overcut_opportunity", "feasible": True},
            shadow_rejoin={"status": "ok", "predicted_rejoin_position": 3},
        )
        report = shadow_strategy_evidence(ctx)
        self.assertTrue(report.available)
        self.assertIsNotNone(report.result["undercut_overcut"])
        self.assertIsNotNone(report.result["rejoin"])
        self.assertEqual(report.result["undercut_overcut"]["recommendation"], "overcut_opportunity")
        self.assertEqual(report.result["rejoin"]["predicted_rejoin_position"], 3)

    def test_empty_dicts_return_unavailable(self) -> None:
        ctx = _ctx(shadow_state="ok", shadow_strategy={}, shadow_rejoin={})
        report = shadow_strategy_evidence(ctx)
        self.assertFalse(report.available)
        self.assertIn("no shadow strategy evidence", report.error or "")


class PreraceStrategySnapshotTests(unittest.TestCase):
    """Phase 10 prerace snapshot adapter tests."""

    def test_missing_file_returns_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("telemetry.voice_talkback.v2.tools.find_backend_dir", return_value=Path(tmp)):
                ctx = _ctx()
                report = prerace_strategy_snapshot(ctx)
                self.assertEqual(report.name, "prerace_strategy_snapshot")
                self.assertFalse(report.available)
                self.assertEqual(report.source, "missing")
                self.assertIn("does not exist", report.error or "")

    def test_corrupt_file_returns_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot_file = root / "models" / "phase10" / "prerace_snapshot.json"
            snapshot_file.parent.mkdir(parents=True, exist_ok=True)
            snapshot_file.write_text("not valid json{{{", encoding="utf-8")

            with patch("telemetry.voice_talkback.v2.tools.find_backend_dir", return_value=root):
                ctx = _ctx()
                report = prerace_strategy_snapshot(ctx)
                self.assertFalse(report.available)
                self.assertEqual(report.source, "error")
                self.assertIn("cannot read snapshot", report.error or "")

    def test_non_dict_snapshot_returns_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot_file = root / "models" / "phase10" / "prerace_snapshot.json"
            snapshot_file.parent.mkdir(parents=True, exist_ok=True)
            snapshot_file.write_text(json.dumps([1, 2, 3]), encoding="utf-8")

            with patch("telemetry.voice_talkback.v2.tools.find_backend_dir", return_value=root):
                ctx = _ctx()
                report = prerace_strategy_snapshot(ctx)
                self.assertFalse(report.available)
                self.assertEqual(report.source, "error")
                self.assertIn("not a valid dict", report.error or "")

    def test_empty_snapshot_returns_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot_file = root / "models" / "phase10" / "prerace_snapshot.json"
            snapshot_file.parent.mkdir(parents=True, exist_ok=True)
            snapshot_file.write_text(json.dumps({}), encoding="utf-8")

            with patch("telemetry.voice_talkback.v2.tools.find_backend_dir", return_value=root):
                ctx = _ctx()
                report = prerace_strategy_snapshot(ctx)
                self.assertFalse(report.available)
                self.assertIn("no prerace plan", report.error or "")

    def test_valid_snapshot_returns_plan_with_operational_promoted_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot_file = root / "models" / "phase10" / "prerace_snapshot.json"
            snapshot_file.parent.mkdir(parents=True, exist_ok=True)

            fixture = {
                "current": {
                    "status": "ready",
                    "version": "phase10_prerace_v1",
                    "time_basis": "anchor",
                    "margin_to_next_ms": 1500.0,
                    "tied": False,
                    "session": {
                        "session_uid": "race-123",
                        "total_laps": 71,
                    },
                    "recommended": {
                        "stops": 1,
                        "pit_laps": [35],
                        "compounds": ["SOFT"],
                    },
                },
            }
            snapshot_file.write_text(json.dumps(fixture), encoding="utf-8")

            with patch("telemetry.voice_talkback.v2.tools.find_backend_dir", return_value=root):
                ctx = _ctx()
                report = prerace_strategy_snapshot(ctx)
                self.assertTrue(report.available)
                self.assertEqual(report.source, "phase10_prerace")
                self.assertIsNone(report.error)
                self.assertFalse(report.result["operational_promoted"])
                self.assertEqual(report.result["status"], "ready")
                self.assertEqual(report.result["version"], "phase10_prerace_v1")
                self.assertEqual(report.result["session_uid"], "race-123")
                self.assertEqual(report.result["recommended_stops"], 1)
                self.assertEqual(report.result["recommended_pit_laps"], [35])
                self.assertEqual(report.result["recommended_compounds"], ["SOFT"])
                self.assertEqual(report.result["margin_to_next_ms"], 1500.0)
                self.assertFalse(report.result["tied"])

    def test_provisional_snapshot_still_returns_with_operational_promoted_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot_file = root / "models" / "phase10" / "prerace_snapshot.json"
            snapshot_file.parent.mkdir(parents=True, exist_ok=True)

            fixture = {
                "current": {
                    "status": "provisional",
                    "version": "phase10_prerace_v1",
                    "time_basis": "relative",
                    "session": {"session_uid": "race-456"},
                    "recommended": {
                        "stops": 2,
                        "pit_laps": [20, 40],
                        "compounds": ["MEDIUM", "HARD"],
                    },
                },
            }
            snapshot_file.write_text(json.dumps(fixture), encoding="utf-8")

            with patch("telemetry.voice_talkback.v2.tools.find_backend_dir", return_value=root):
                ctx = _ctx()
                report = prerace_strategy_snapshot(ctx)
                self.assertTrue(report.available)
                self.assertEqual(report.result["status"], "provisional")
                self.assertFalse(report.result["operational_promoted"])
                self.assertEqual(report.result["recommended_stops"], 2)

    def test_backend_dir_error_returns_unavailable(self) -> None:
        with patch("telemetry.voice_talkback.v2.tools.find_backend_dir", side_effect=RuntimeError("no backend")):
            ctx = _ctx()
            report = prerace_strategy_snapshot(ctx)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "error")
            self.assertIn("cannot locate backend directory", report.error or "")


class ReadOnlyConstraintTests(unittest.TestCase):
    """Verify adapters do not call restricted operations."""

    def test_shadow_adapter_does_not_open_database(self) -> None:
        import telemetry.lap_builder as laps

        def refuse(*_args, **_kwargs):
            raise AssertionError("database connection opened")

        with patch.object(laps, "connect", refuse):
            ctx = _ctx(shadow_state="ok", shadow_strategy={"recommendation": "undercut_opportunity"})
            report = shadow_strategy_evidence(ctx)
            self.assertTrue(report.available)

    def test_prerace_adapter_does_not_open_database(self) -> None:
        import telemetry.lap_builder as laps

        def refuse(*_args, **_kwargs):
            raise AssertionError("database connection opened")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot_file = root / "models" / "phase10" / "prerace_snapshot.json"
            snapshot_file.parent.mkdir(parents=True, exist_ok=True)
            fixture = {
                "current": {
                    "status": "ready",
                    "session": {"session_uid": "test"},
                    "recommended": {"stops": 1, "pit_laps": [30], "compounds": ["SOFT"]},
                }
            }
            snapshot_file.write_text(json.dumps(fixture), encoding="utf-8")

            with patch.object(laps, "connect", refuse):
                with patch("telemetry.voice_talkback.v2.tools.find_backend_dir", return_value=root):
                    ctx = _ctx()
                    report = prerace_strategy_snapshot(ctx)
                    self.assertTrue(report.available)

    def test_shadow_adapter_does_not_call_search_plans(self) -> None:
        import telemetry.prerace_strategy as prerace

        def refuse(*_args, **_kwargs):
            raise AssertionError("search_plans called")

        with patch.object(prerace, "search_plans", refuse):
            ctx = _ctx(shadow_state="ok", shadow_strategy={"recommendation": "undercut_opportunity"})
            report = shadow_strategy_evidence(ctx)
            self.assertTrue(report.available)

    def test_prerace_adapter_does_not_call_search_plans(self) -> None:
        import telemetry.prerace_strategy as prerace

        def refuse(*_args, **_kwargs):
            raise AssertionError("search_plans called")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot_file = root / "models" / "phase10" / "prerace_snapshot.json"
            snapshot_file.parent.mkdir(parents=True, exist_ok=True)
            fixture = {
                "current": {
                    "status": "ready",
                    "session": {"session_uid": "test"},
                    "recommended": {"stops": 1, "pit_laps": [30], "compounds": ["SOFT"]},
                }
            }
            snapshot_file.write_text(json.dumps(fixture), encoding="utf-8")

            with patch.object(prerace, "search_plans", refuse):
                with patch("telemetry.voice_talkback.v2.tools.find_backend_dir", return_value=root):
                    ctx = _ctx()
                    report = prerace_strategy_snapshot(ctx)
                    self.assertTrue(report.available)

    def test_prerace_adapter_does_not_call_build_prerace(self) -> None:
        import telemetry.prerace_strategy as prerace

        def refuse(*_args, **_kwargs):
            raise AssertionError("build_prerace called")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot_file = root / "models" / "phase10" / "prerace_snapshot.json"
            snapshot_file.parent.mkdir(parents=True, exist_ok=True)
            fixture = {
                "current": {
                    "status": "ready",
                    "session": {"session_uid": "test"},
                    "recommended": {"stops": 1, "pit_laps": [30], "compounds": ["SOFT"]},
                }
            }
            snapshot_file.write_text(json.dumps(fixture), encoding="utf-8")

            with patch.object(prerace, "build_prerace", refuse):
                with patch("telemetry.voice_talkback.v2.tools.find_backend_dir", return_value=root):
                    ctx = _ctx()
                    report = prerace_strategy_snapshot(ctx)
                    self.assertTrue(report.available)

    def test_adapters_do_not_write_files(self) -> None:
        # Shadow adapter reads from context, no file I/O
        ctx = _ctx(shadow_state="ok", shadow_strategy={"recommendation": "undercut_opportunity"})
        report = shadow_strategy_evidence(ctx)
        self.assertTrue(report.available)

        # Prerace adapter only reads, never writes
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot_file = root / "models" / "phase10" / "prerace_snapshot.json"
            snapshot_file.parent.mkdir(parents=True, exist_ok=True)
            fixture = {
                "current": {
                    "status": "ready",
                    "session": {"session_uid": "test"},
                    "recommended": {"stops": 1, "pit_laps": [30], "compounds": ["SOFT"]},
                }
            }
            original_content = json.dumps(fixture)
            snapshot_file.write_text(original_content, encoding="utf-8")

            with patch("telemetry.voice_talkback.v2.tools.find_backend_dir", return_value=root):
                ctx = _ctx()
                report = prerace_strategy_snapshot(ctx)
                self.assertTrue(report.available)

            # Verify file was not modified
            self.assertEqual(snapshot_file.read_text(encoding="utf-8"), original_content)


if __name__ == "__main__":
    unittest.main()
