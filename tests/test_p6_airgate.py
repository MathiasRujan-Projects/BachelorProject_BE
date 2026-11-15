"""P6 on-air allowlist (Build 2)."""
from __future__ import annotations

import os
import unittest
from unittest import mock

from telemetry.engineer_v2.p6_airgate import (
    detector_air_decision,
    may_publish_on_air,
    p6_live_enabled,
    p6_on_air_detectors,
)
from telemetry.engineer_v2.p6_tick import P6Candidate


class P6AirgateTests(unittest.TestCase):
    def test_default_on_air_sim_only(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("F1_ENGINEER_V2_P6_ON_AIR", None)
            self.assertEqual(p6_on_air_detectors(), frozenset({"sim_alternative_loss"}))

    def test_forecast_stays_shadow_without_e0(self) -> None:
        cand = P6Candidate("forecast_tyre_cliff", ("e0=blocked",), "Cliff in 2 laps.", disposition="shadow")
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_ON_AIR": "forecast_tyre_cliff,sim_alternative_loss"}):
            with mock.patch(
                "telemetry.engineer_v2.p6_airgate.forecast_beats_naive_from_e0",
                return_value=False,
            ):
                self.assertEqual(detector_air_decision("forecast_tyre_cliff", cand), "shadow")

    def test_sim_on_air_when_allowed(self) -> None:
        cand = P6Candidate("sim_alternative_loss", ("alternative_loss_s=2.4",), "Two seconds slower.", disposition="kept")
        self.assertEqual(detector_air_decision("sim_alternative_loss", cand), "on_air")
        self.assertTrue(
            may_publish_on_air(
                live_mode=True,
                detector_id="sim_alternative_loss",
                candidate=cand,
                spoken="Two seconds slower.",
                grounding="passed",
            )
        )

    def test_live_flag(self) -> None:
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LIVE": "1"}):
            self.assertTrue(p6_live_enabled())