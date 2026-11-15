"""P6 cliff lap normalization and render."""
from __future__ import annotations

import math
import os
import unittest
from unittest import mock

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_RADIO_PLANNER", "rules")

from telemetry.engineer_v2.contract import Dialogue, Fact, RaceFacts
from telemetry.engineer_v2.model_facts import ModelFacts
from telemetry.engineer_v2.p6_cliff import normalize_cliff_laps, render_cliff_candidate
from telemetry.engineer_v2.p6_grounding import proactive_results_grounded
from telemetry.engineer_v2.p6_tick import run_p6_tick
from telemetry.engineer_v2.p6_render import (
    build_proactive_render_context,
    en_lap_word,
    it_lap_word,
    render_cliff_variant,
    render_proactive_variant,
)
from telemetry.engineer_v2.contract import RaceFacts


class P6CliffTests(unittest.TestCase):
    def test_normalize_rejects_bool_and_nan(self) -> None:
        self.assertIsNone(normalize_cliff_laps(True))
        self.assertIsNone(normalize_cliff_laps(math.nan))

    def test_normalize_accepts_true_integers_only(self) -> None:
        self.assertEqual(normalize_cliff_laps(1.0), 1)
        self.assertIsNone(normalize_cliff_laps(2.4))
        self.assertIsNone(normalize_cliff_laps(1.04))

    def test_cliff_variants_singular_lap_and_giro(self) -> None:
        self.assertIn("lap", render_cliff_candidate(1))
        self.assertIn("laps", render_cliff_candidate(2))
        self.assertEqual(en_lap_word(1), "lap")
        self.assertEqual(it_lap_word(1), "giro")
        self.assertIn("giri", render_cliff_variant("cliff_it_1", 2))

    def test_build_render_context_cliff_it_variant(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LANGUAGE": "it"}):
            ctx = build_proactive_render_context(
                detector_id="forecast_tyre_cliff",
                evidence=("tyre_laps_to_cliff=2",),
                spoken_candidate="",
                facts=facts,
            )
            assert ctx is not None
            text = render_proactive_variant("cliff_it_2", ctx)
            assert text
            self.assertIn("previsione", text)
            self.assertIn("degrado", text)
            self.assertNotIn("forecast", text.lower())

    def test_cliff_it_3_italian_wording(self) -> None:
        one = render_cliff_variant("cliff_it_3", 1)
        two = render_cliff_variant("cliff_it_3", 2)
        self.assertIn("previsione", one)
        self.assertIn("giro", one)
        self.assertNotIn("forecast", one.lower())
        self.assertIn("giri", two)

    def _facts(self) -> RaceFacts:
        return RaceFacts(
            session_uid="race-p6",
            decision_fresh=True,
            action="STAY_OUT",
            live_lap=Fact(18, "observed_udp", fresh=True, unit="laps"),
        )

    def _model(self, laps: int = 2) -> ModelFacts:
        return ModelFacts(tyre_laps_to_cliff=Fact(laps, "phase5_forecast", True, "laps"))

    def _forecast_rows(self, laps: int) -> list[dict]:
        return [
            {
                "name": "forecast_outlook",
                "available": True,
                "result": {"tyre_laps_to_cliff": laps, "beats_naive": True},
            }
        ]

    def test_cliff_spoken_in_italian_via_variant_picker(self) -> None:
        laps = 2
        rows = self._forecast_rows(laps)
        env = {
            "F1_ENGINEER_V2_P6_SHADOW": "1",
            "F1_ENGINEER_V2_P6_LANGUAGE": "it",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            with mock.patch(
                "telemetry.engineer_v2.p6_tick.forecast_beats_naive_from_e0",
                return_value=True,
            ):
                result = run_p6_tick(
                    None,
                    self._facts(),
                    Dialogue(),
                    shadow=True,
                    model=self._model(laps),
                    tool_rows=rows,
                )
        assert result is not None
        self.assertIn("giri", result.spoken_text)
        self.assertIn("limite", result.spoken_text.lower())
        self.assertNotIn("tyre", result.spoken_text.lower())
        self.assertEqual(result.trace_record["guards"]["grounding"], "passed")
        self.assertTrue(
            proactive_results_grounded(
                result.spoken_text,
                rows,
                detector_id="forecast_tyre_cliff",
                facts=self._facts().public(),
            )
        )

    def test_cliff_singular_giro_when_one_lap_it(self) -> None:
        rows = self._forecast_rows(1)
        env = {"F1_ENGINEER_V2_P6_SHADOW": "1", "F1_ENGINEER_V2_P6_LANGUAGE": "it"}
        with mock.patch.dict(os.environ, env, clear=False):
            with mock.patch(
                "telemetry.engineer_v2.p6_tick.forecast_beats_naive_from_e0",
                return_value=True,
            ):
                result = run_p6_tick(
                    None,
                    self._facts(),
                    Dialogue(),
                    shadow=True,
                    model=self._model(1),
                    tool_rows=rows,
                )
        assert result is not None
        self.assertIn("giro", result.spoken_text)
        self.assertNotIn("giri", result.spoken_text)