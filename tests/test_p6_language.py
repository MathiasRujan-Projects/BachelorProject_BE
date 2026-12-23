"""P6 proactive language tags."""
from __future__ import annotations

import os
import unittest
from unittest import mock

from telemetry.engineer_v2.p6_render import (
    normalize_p6_language,
    p6_proactive_language,
    proactive_variant_ids_for_language,
)


class P6LanguageTests(unittest.TestCase):
    def test_normalize_it_tags(self) -> None:
        for raw in ("it", "IT", "it-IT", "it_IT"):
            self.assertEqual(normalize_p6_language(raw), "it")
        self.assertEqual(normalize_p6_language("item"), "en")
        self.assertEqual(normalize_p6_language("en"), "en")

    def test_variant_set_excludes_cross_language(self) -> None:
        en_ids = proactive_variant_ids_for_language("sim_alternative_loss", "en")
        it_ids = proactive_variant_ids_for_language("sim_alternative_loss", "it")
        self.assertIn("0", en_ids)
        self.assertTrue(any("_en_" in v for v in en_ids))
        self.assertFalse(any("_it_" in v for v in en_ids))
        self.assertIn("0", it_ids)
        self.assertTrue(any("_it_" in v for v in it_ids))
        self.assertFalse(any("_en_" in v for v in it_ids))

    def test_p6_proactive_language_env(self) -> None:
        with mock.patch.dict(os.environ, {"F1_ANSWER_ITALIAN": "1"}, clear=False):
            self.assertEqual(p6_proactive_language(), "it")
        with mock.patch.dict(os.environ, {"F1_ANSWER_ITALIAN": "0"}, clear=False):
            self.assertEqual(p6_proactive_language(), "en")

    def test_talkback_language_does_not_switch_p6(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"TALKBACK_LANGUAGE": "it-IT", "F1_ANSWER_ITALIAN": "0"},
            clear=False,
        ):
            self.assertEqual(p6_proactive_language(), "en")


if __name__ == "__main__":
    unittest.main()