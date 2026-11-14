"""P6 cliff lap normalization and render."""
from __future__ import annotations

import math
import unittest

from telemetry.engineer_v2.p6_cliff import normalize_cliff_laps, render_cliff_candidate
from telemetry.engineer_v2.p6_render import en_lap_word, it_lap_word, render_cliff_variant


class P6CliffTests(unittest.TestCase):
    def test_normalize_rejects_bool_and_nan(self) -> None:
        self.assertIsNone(normalize_cliff_laps(True))
        self.assertIsNone(normalize_cliff_laps(math.nan))

    def test_normalize_rounds_explicitly(self) -> None:
        self.assertEqual(normalize_cliff_laps(2.4), 2)
        self.assertEqual(normalize_cliff_laps(1.0), 1)

    def test_cliff_variants_singular_lap_and_giro(self) -> None:
        self.assertIn("lap", render_cliff_candidate(1))
        self.assertIn("laps", render_cliff_candidate(2))
        self.assertEqual(en_lap_word(1), "lap")
        self.assertEqual(it_lap_word(1), "giro")
        self.assertIn("giri", render_cliff_variant("cliff_it_1", 2))