"""E0 artifact validation (P6-8)."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from telemetry.engineer_v2.e0_forecast_eval import build_e0_forecast_report, write_e0_forecast_report
from telemetry.engineer_v2.e0_forecast_gate import E0_SCHEMA, e0_gate_passed, validate_e0_artifact
from telemetry.engineer_v2.tools_registry import forecast_beats_naive_from_e0


def _valid_payload(*, beats: bool = True) -> dict:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "schema": E0_SCHEMA,
        "beats_persistence": beats,
        "generated_at_utc": now,
        "laps_evaluated": 250,
        "phase5_model_version": "phase5_v2",
        "data_version": "tests/replay/real",
    }


class E0GateTests(unittest.TestCase):
    def test_rejects_string_true(self) -> None:
        payload = _valid_payload()
        payload["beats_persistence"] = "true"
        ok, reason = validate_e0_artifact(payload)
        self.assertFalse(ok)
        self.assertEqual(reason, "beats_not_strict_bool")

    def test_rejects_numeric_one(self) -> None:
        payload = _valid_payload()
        payload["beats_persistence"] = 1
        ok, reason = validate_e0_artifact(payload)
        self.assertFalse(ok)
        self.assertEqual(reason, "beats_not_strict_bool")

    def test_rejects_schema_mismatch(self) -> None:
        payload = _valid_payload()
        payload["schema"] = "other"
        ok, reason = validate_e0_artifact(payload)
        self.assertEqual(reason, "schema_mismatch")

    def test_rejects_alias_conflict(self) -> None:
        payload = _valid_payload(beats=True)
        payload["forecast_beats_persistence"] = False
        ok, reason = validate_e0_artifact(payload)
        self.assertEqual(reason, "alias_conflict")

    def test_rejects_missing_model_version(self) -> None:
        payload = _valid_payload()
        del payload["phase5_model_version"]
        ok, reason = validate_e0_artifact(payload)
        self.assertEqual(reason, "model_version_missing")

    def test_rejects_future_generated_at(self) -> None:
        payload = _valid_payload()
        future = datetime.now(timezone.utc) + timedelta(minutes=30)
        payload["generated_at_utc"] = future.strftime("%Y-%m-%dT%H:%M:%SZ")
        ok, reason = validate_e0_artifact(payload, now=datetime.now(timezone.utc))
        self.assertEqual(reason, "generated_at_future")

    def test_rejects_stale_artifact(self) -> None:
        payload = _valid_payload()
        old = datetime.now(timezone.utc) - timedelta(days=400)
        payload["generated_at_utc"] = old.strftime("%Y-%m-%dT%H:%M:%SZ")
        ok, reason = validate_e0_artifact(payload, now=datetime.now(timezone.utc))
        self.assertEqual(reason, "artifact_stale")

    def test_forecast_beats_naive_from_e0_honest_report(self) -> None:
        report = build_e0_forecast_report()
        self.assertFalse(report["beats_persistence"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "phase5_forecast_vs_persistence.json"
            write_e0_forecast_report(report, path=path)
            with mock.patch("telemetry.engineer_v2.tools_registry.e0_forecast_report_path", return_value=path):
                self.assertFalse(forecast_beats_naive_from_e0())
        ok, _ = validate_e0_artifact(report)
        self.assertTrue(ok)
        self.assertFalse(e0_gate_passed(report))