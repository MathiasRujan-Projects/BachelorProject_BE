"""Per-session driver tyre names (no C-codes on the radio)."""
from __future__ import annotations

import unittest

from telemetry.driver_tyre_speech import (
    SessionTyreMap,
    driver_compound_name,
    driver_facing_plan_line,
    driver_plan_text,
    learn_from_telemetry,
    map_from_labels,
    replace_c_codes_in_text,
    resolve_map,
    speak_plan_line,
)
from telemetry.strategy_sim import parse_compound_token


class SessionMapLearnTests(unittest.TestCase):
    def setUp(self) -> None:
        from telemetry.driver_tyre_speech import clear_all_session_maps

        clear_all_session_maps()

    def test_learns_from_visual_pairs(self) -> None:
        m = SessionTyreMap()
        # Actual C3 (18) shown as soft (visual 16) — common when nomination differs from code table.
        m.observe_pair(18, 16)
        self.assertEqual(m.slot_for_actual(18), "softs")
        self.assertEqual(driver_compound_name(18, strategy={"cost_basis": {"tyre_labels": m.to_label_dict()}}, style="speech"), "softs")

    def test_telemetry_path(self) -> None:
        tel = {
            "tyre_data": {"tyre_compound_actual": 17, "tyre_compound_visual": 17},
            "cars_compounds": [
                {"index": 1, "tyre_compound_actual": 19, "tyre_compound_visual": 16},
                {"index": 2, "tyre_compound_actual": 20, "tyre_compound_visual": 18},
            ],
        }
        m = learn_from_telemetry(tel, session_uid="99")
        self.assertEqual(m.slot_for_actual(17), "mediums")
        self.assertEqual(m.slot_for_actual(19), "softs")
        self.assertEqual(m.slot_for_actual(20), "hards")

    def test_fallback_relative_c_order(self) -> None:
        m = SessionTyreMap()
        m.dry_actuals.update({16, 18, 20})  # C5, C3, C1 nominated
        self.assertEqual(m.slot_for_actual(16), "softs")
        self.assertEqual(m.slot_for_actual(18), "mediums")
        self.assertEqual(m.slot_for_actual(20), "hards")

    def test_two_compound_weekend(self) -> None:
        m = SessionTyreMap()
        m.dry_actuals.update({17, 19})  # C4 and C2: lower C number is the harder compound.
        self.assertEqual(m.slot_for_actual(19), "hards")
        self.assertEqual(m.slot_for_actual(17), "softs")


class TrackNominationTests(unittest.TestCase):
    def setUp(self) -> None:
        from telemetry.driver_tyre_speech import clear_all_session_maps

        clear_all_session_maps()

    def test_monza_mapping_differs_from_mexico(self) -> None:
        monza = map_from_labels({"17": "softs", "18": "mediums"})
        mexico = map_from_labels({"17": "mediums", "18": "hards"})
        self.assertEqual(driver_compound_name(17, labels=monza.to_label_dict(), style="speech"), "softs")
        self.assertEqual(driver_compound_name(17, labels=mexico.to_label_dict(), style="plan"), "medium")
        self.assertEqual(driver_compound_name(18, labels=mexico.to_label_dict(), style="plan"), "hard")


class DriverTextTests(unittest.TestCase):
    def setUp(self) -> None:
        from telemetry.driver_tyre_speech import clear_all_session_maps

        clear_all_session_maps()

    def test_plan_text_has_no_c_codes(self) -> None:
        labels = {"17": "mediums", "18": "hards"}
        plan = {"stops": [{"lap": 33, "compound": 18, "compound_name": "C3"}], "repair_front_wing": False}
        spoken = driver_plan_text(plan, labels=labels)
        self.assertEqual(spoken, "lap 33 hard")
        self.assertNotIn("C3", spoken or "")

    def test_replace_in_legacy_plan_string(self) -> None:
        text = replace_c_codes_in_text("lap 35 C3, lap 51 C1", labels={"18": "mediums", "20": "hards"})
        self.assertNotIn("C3", text)
        self.assertIn("medium", text)
        self.assertIn("hard", text)

    def test_speak_plan(self) -> None:
        out = speak_plan_line("lap 35 C3", {"recommended_tyre": "mediums", "cost_basis": {"tyre_labels": {"18": "mediums"}}})
        self.assertIn("medium", out.lower())
        self.assertNotIn("C3", out)

    def test_speak_plan_unknown_name(self) -> None:
        out = speak_plan_line("lap 35 C3", {})
        self.assertNotIn("C3", out)
        self.assertIn("no soft, medium, or hard", out.lower())

    def test_driver_facing_plan_line(self) -> None:
        self.assertEqual(
            driver_facing_plan_line("lap 22 C4, lap 48 C3", labels={"17": "mediums", "18": "softs"}),
            "lap 22 medium, lap 48 soft",
        )


class NewPlanRadioTests(unittest.TestCase):
    def setUp(self) -> None:
        from telemetry.driver_tyre_speech import clear_all_session_maps

        clear_all_session_maps()

    def test_pit_exit_plan_line_uses_driver_names(self) -> None:
        from telemetry.strategy_sim import new_plan_radio_line

        line = new_plan_radio_line(
            {
                "compound": 18,
                "compound_name": "C3",
                "plan_text": "lap 11 C1, new wing",
                "stops_remaining": 1,
                "provisional": True,
            },
            labels={"18": "softs", "20": "hards"},
        )
        self.assertNotIn("Stop confirmed", line)
        self.assertNotIn("Provisional", line)
        self.assertIn("Plan: lap 11 hard, new wing.", line)
        self.assertIn("One more stop.", line)
        self.assertNotRegex(line, r"\bC[0-6]\b")


class EmptyMapNoCCodesTests(unittest.TestCase):
    """Driver paths must not speak C-codes when the session map is empty."""

    def setUp(self) -> None:
        from telemetry.driver_tyre_speech import clear_all_session_maps

        clear_all_session_maps()

    def test_wet_weather_spoken_compound(self) -> None:
        from telemetry.wet_weather_radio import _spoken_compound

        for token in ("C3", "c4", "C5"):
            out = _spoken_compound(token)
            self.assertNotRegex(out, r"[Cc]\d", msg=out)

    def test_query_spoken_compound(self) -> None:
        from telemetry.voice_talkback.query import _spoken_compound

        self.assertIsNone(_spoken_compound("C3", None))
        self.assertIsNone(_spoken_compound("c4", {}))

    def test_driver_intent_generic_fallback(self) -> None:
        from telemetry.voice_talkback.driver_intent import _spoken_compound_or_generic

        ctx = type("_Ctx", (), {"session_uid": 1, "brief_snapshot": {}})()
        phrase = _spoken_compound_or_generic("C4", ctx=ctx)
        self.assertNotRegex(phrase, r"[Cc]\d")
        self.assertEqual(phrase, "the planned tyre")


class ParseCompoundSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        from telemetry.driver_tyre_speech import clear_all_session_maps

        clear_all_session_maps()

    def test_italian_media_maps_via_labels(self) -> None:
        basis = {"tyre_labels": {"17": "softs", "18": "mediums"}, "models": {"17": {}, "18": {}}}
        self.assertEqual(parse_compound_token("media", basis), 18)
        self.assertEqual(parse_compound_token("morbida", basis), 17)
        self.assertEqual(parse_compound_token("C5", basis), 16)

    def test_soft_maps_to_session_not_global_table(self) -> None:
        basis = {"tyre_labels": {"19": "softs"}, "models": {"19": {}}}
        self.assertEqual(parse_compound_token("soft", basis), 19)
        self.assertEqual(parse_compound_token("le dure", basis), None)  # no hard allocated


if __name__ == "__main__":
    unittest.main()