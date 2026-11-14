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
                "candidates": [{"traffic_risk": "clean_air"}],
            },
            shadow_rejoin={"status": "ok", "traffic_risk": "clean_air"},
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

    def test_shadow_traffic_from_pit_train_candidate(self) -> None:
        ctx = _ctx(
            shadow_state="ok",
            shadow_strategy={
                "recommendation": "undercut_opportunity",
                "feasible": True,
                "candidates": [{"traffic_risk": "pit_train"}],
            },
        )
        report = shadow_strategy_evidence(ctx)
        self.assertTrue(report.result["undercut_overcut"]["traffic_high"])
        self.assertIn("pit_train", report.result["undercut_overcut"]["candidate_traffic_risks"])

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
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value={}):
            ctx = _ctx(session_uid="test-session-1")
            report = prerace_strategy_snapshot(ctx)
            self.assertEqual(report.name, "prerace_strategy_snapshot")
            self.assertFalse(report.available)
            self.assertEqual(report.source, "missing")
            self.assertIn("does not exist or is empty", report.error or "")

    def test_corrupt_file_returns_unavailable(self) -> None:
        def broken_loader():
            import json
            raise json.JSONDecodeError("bad", "doc", 0)

        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", side_effect=broken_loader):
            ctx = _ctx(session_uid="test-session-1")
            report = prerace_strategy_snapshot(ctx)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "error")
            self.assertIn("snapshot load failed", report.error or "")

    def test_non_dict_snapshot_returns_unavailable(self) -> None:
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=[1, 2, 3]):
            ctx = _ctx(session_uid="test-session-1")
            report = prerace_strategy_snapshot(ctx)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "missing")
            self.assertIn("does not exist or is empty", report.error or "")

    def test_empty_snapshot_returns_unavailable(self) -> None:
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value={}):
            ctx = _ctx(session_uid="test-session-1")
            report = prerace_strategy_snapshot(ctx)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "missing")
            self.assertIn("does not exist or is empty", report.error or "")

    def test_valid_snapshot_returns_plan_with_operational_promoted_false(self) -> None:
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

        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            ctx = _ctx(session_uid="race-123")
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

        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            ctx = _ctx(session_uid="race-456")
            report = prerace_strategy_snapshot(ctx)
            self.assertTrue(report.available)
            self.assertEqual(report.result["status"], "provisional")
            self.assertFalse(report.result["operational_promoted"])
            self.assertEqual(report.result["recommended_stops"], 2)

    def test_snapshot_load_error_returns_unavailable(self) -> None:
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", side_effect=RuntimeError("load failed")):
            ctx = _ctx(session_uid="test-session-1")
            report = prerace_strategy_snapshot(ctx)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "error")
            self.assertIn("snapshot load failed", report.error or "")

    def test_other_session_returns_unavailable(self) -> None:
        """Snapshot for a different session_uid returns unavailable."""
        fixture = {
            "current": {
                "status": "ready",
                "session": {"session_uid": "race-123"},
                "recommended": {"stops": 1, "pit_laps": [30], "compounds": ["SOFT"]},
            }
        }

        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            ctx = _ctx(session_uid="race-999")  # Different session
            report = prerace_strategy_snapshot(ctx)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "other_session")
            self.assertIn("snapshot is for session", report.error or "")

    def test_context_missing_session_uid_returns_identity_unverified(self) -> None:
        """Context without session_uid cannot verify identity."""
        fixture = {
            "current": {
                "status": "ready",
                "session": {"session_uid": "race-123"},
                "recommended": {"stops": 1, "pit_laps": [30], "compounds": ["SOFT"]},
            }
        }

        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            ctx = _ctx(session_uid=None)  # No session_uid in context
            report = prerace_strategy_snapshot(ctx)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "identity_unverified")
            self.assertIn("context session_uid missing", report.error or "")

    def test_snapshot_missing_session_uid_returns_identity_unverified(self) -> None:
        """Snapshot without session_uid cannot verify identity."""
        fixture = {
            "current": {
                "status": "ready",
                "session": {},  # No session_uid in snapshot
                "recommended": {"stops": 1, "pit_laps": [30], "compounds": ["SOFT"]},
            }
        }

        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            ctx = _ctx(session_uid="race-123")
            report = prerace_strategy_snapshot(ctx)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "identity_unverified")
            self.assertIn("snapshot session_uid missing", report.error or "")

    def test_matching_session_uid_returns_data(self) -> None:
        """Matching session_uid allows snapshot data to be returned."""
        fixture = {
            "current": {
                "status": "ready",
                "version": "phase10_prerace_v1",
                "session": {"session_uid": "12345"},
                "recommended": {"stops": 1, "pit_laps": [30], "compounds": ["SOFT"]},
            }
        }

        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            ctx = _ctx(session_uid="12345")
            report = prerace_strategy_snapshot(ctx)
            self.assertTrue(report.available)
            self.assertEqual(report.source, "phase10_prerace")
            self.assertFalse(report.result["operational_promoted"])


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

        fixture = {
            "current": {
                "status": "ready",
                "session": {"session_uid": "test-123"},
                "recommended": {"stops": 1, "pit_laps": [30], "compounds": ["SOFT"]},
            }
        }

        with patch.object(laps, "connect", refuse):
            with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
                ctx = _ctx(session_uid="test-123")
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

        fixture = {
            "current": {
                "status": "ready",
                "session": {"session_uid": "test-456"},
                "recommended": {"stops": 1, "pit_laps": [30], "compounds": ["SOFT"]},
            }
        }

        with patch.object(prerace, "search_plans", refuse):
            with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
                ctx = _ctx(session_uid="test-456")
                report = prerace_strategy_snapshot(ctx)
                self.assertTrue(report.available)

    def test_prerace_adapter_does_not_call_build_prerace(self) -> None:
        import telemetry.prerace_strategy as prerace

        def refuse(*_args, **_kwargs):
            raise AssertionError("build_prerace called")

        fixture = {
            "current": {
                "status": "ready",
                "session": {"session_uid": "test-789"},
                "recommended": {"stops": 1, "pit_laps": [30], "compounds": ["SOFT"]},
            }
        }

        with patch.object(prerace, "build_prerace", refuse):
            with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
                ctx = _ctx(session_uid="test-789")
                report = prerace_strategy_snapshot(ctx)
                self.assertTrue(report.available)

    def test_adapters_do_not_write_files(self) -> None:
        # Shadow adapter reads from context, no file I/O
        ctx = _ctx(shadow_state="ok", shadow_strategy={"recommendation": "undercut_opportunity"})
        report = shadow_strategy_evidence(ctx)
        self.assertTrue(report.available)

        # Prerace adapter only reads via load_snapshot, never writes
        import telemetry.prerace_strategy as prerace

        write_called = {"value": False}

        def track_write(*_args, **_kwargs):
            write_called["value"] = True
            raise AssertionError("save_snapshot should not be called")

        fixture = {
            "current": {
                "status": "ready",
                "session": {"session_uid": "write-test-123"},
                "recommended": {"stops": 1, "pit_laps": [30], "compounds": ["SOFT"]},
            }
        }

        with patch.object(prerace, "save_snapshot", track_write):
            with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
                ctx = _ctx(session_uid="write-test-123")
                report = prerace_strategy_snapshot(ctx)
                self.assertTrue(report.available)
                self.assertFalse(write_called["value"], "save_snapshot was called")


if __name__ == "__main__":
    unittest.main()
