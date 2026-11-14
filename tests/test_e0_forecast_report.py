"""E0 artifact builder on replay/real fixtures (P6-8)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from telemetry.engineer_v2.e0_forecast_eval import (
    build_e0_forecast_report,
    discover_replay_real_fixtures,
    load_e0_forecast_report,
    write_e0_forecast_report,
)


class E0ForecastReportTests(unittest.TestCase):
    def test_build_report_on_replay_real(self) -> None:
        self.assertTrue(discover_replay_real_fixtures())
        report = build_e0_forecast_report()
        self.assertIn("beats_persistence", report)
        self.assertIs(report["beats_persistence"], False)
        self.assertGreaterEqual(report["laps_evaluated"], 1)
        metrics = report.get("gate", {}).get("metrics", {})
        self.assertIn("wear_h1", metrics)
        for metric in metrics.values():
            self.assertIn("baselines", metric)

    def test_write_and_load_round_trip(self) -> None:
        report = build_e0_forecast_report()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "phase5_forecast_vs_persistence.json"
            write_e0_forecast_report(report, path=path)
            loaded = load_e0_forecast_report(path)
            self.assertIs(loaded["beats_persistence"], report["beats_persistence"])