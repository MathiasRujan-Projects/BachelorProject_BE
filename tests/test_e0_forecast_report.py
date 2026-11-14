"""E0 artifact and offline runner (P6-8)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telemetry.engineer_v2.e0_forecast_eval import (
    DEFAULT_REPLAY_SOURCES,
    build_e0_forecast_report,
    load_e0_forecast_report,
    write_e0_forecast_report,
)
from telemetry.engineer_v2.tools_registry import forecast_beats_naive_from_e0


class E0ForecastReportTests(unittest.TestCase):
    def test_build_report_has_schema_fields(self) -> None:
        report = build_e0_forecast_report(DEFAULT_REPLAY_SOURCES)
        self.assertIn("beats_persistence", report)
        self.assertIsInstance(report["beats_persistence"], bool)
        self.assertGreater(report["laps_evaluated"], 0)
        self.assertTrue(report["sources"])

    def test_write_and_load_round_trip(self) -> None:
        report = {"beats_persistence": False, "generated_at_utc": "2026-01-01T00:00:00Z", "laps_evaluated": 10}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "phase5_forecast_vs_persistence.json"
            write_e0_forecast_report(report, path=path)
            loaded = load_e0_forecast_report(path)
            self.assertFalse(loaded["beats_persistence"])

    def test_forecast_beats_naive_fail_closed_without_artifact(self) -> None:
        with mock.patch(
            "telemetry.engineer_v2.tools_registry.e0_forecast_report_path",
            return_value=Path("/nonexistent/e0.json"),
        ):
            self.assertFalse(forecast_beats_naive_from_e0())

    def test_forecast_beats_naive_reads_beats_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "phase5_forecast_vs_persistence.json"
            path.write_text(json.dumps({"beats_persistence": True}), encoding="utf-8")
            with mock.patch("telemetry.engineer_v2.tools_registry.e0_forecast_report_path", return_value=path):
                self.assertTrue(forecast_beats_naive_from_e0())