"""P6 cliff lap normalization and render."""
from __future__ import annotations

import math
import unittest

from telemetry.engineer_v2.p6_cliff import normalize_cliff_laps, render_cliff_candidate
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