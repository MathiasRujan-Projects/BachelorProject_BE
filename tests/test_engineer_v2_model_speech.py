"""ConversationLayer quotes validated model facts and withholds the rest.

No network. Phase 5 remains the only pit call.
"""
from __future__ import annotations

import os
import unittest

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"
os.environ.pop("F1_RADIO_GROW", None)

from telemetry.engineer_v2.contract import Dialogue, Fact, RaceFacts  # noqa: E402
from telemetry.engineer_v2.conversation import ConversationLayer  # noqa: E402
from telemetry.engineer_v2.model_facts import ComposedRaceFacts, ModelFacts  # noqa: E402
from telemetry.engineer_v2.turn import _ReplyFacts  # noqa: E402


def _facts(**model_kwargs) -> _ReplyFacts:
    race = RaceFacts(
        session_uid="race-a",
        decision_fresh=True,
        action="STAY_OUT",
        reason="early_stint",
        tyre_wear=Fact({"avg": 42.0}, "observed_udp", True, "pct"),
        fuel_surplus_laps=Fact(8.5, "observed_udp", True, "laps"),
    )
    model = ModelFacts(**model_kwargs)
    return _ReplyFacts(ComposedRaceFacts(race=race, model=model))


class ModelSpeechTests(unittest.TestCase):
    def test_fresh_stint_fuel_margin_and_predictions_are_spoken(self) -> None:
        facts = _facts(
            tyre_laps_to_cliff=Fact(12, "phase5_forecast", True, "laps"),
            fuel_margin_laps=Fact(2.4, "phase5_forecast", True, "laps"),
            next_lap_time_ms=Fact(88000, "phase4_ridge", True, "ms"),
            next_wear_delta=Fact(0.4, "phase4_ridge", True, "pct"),
            prediction_model_name=Fact("phase4_ridge", "phase4_ridge", True),
        )
        layer = ConversationLayer()
        extend = layer.reply("Can we extend this stint?", facts, Dialogue())
        self.assertIn("twelve", extend.text.lower())
        self.assertIn("stint length", extend.text.lower())
        self.assertNotIn("not available", extend.text.lower())
        self.assertIn("not changing the call", extend.text.lower())
        self.assertNotRegex(extend.text.lower(), r"\b(box|stay out)\b")
        fuel = layer.reply("How's my fuel?", facts, Dialogue())
        self.assertIn("eight point five", fuel.text.lower())
        self.assertIn("over the distance", fuel.text.lower())
        self.assertIn("two point four", fuel.text.lower())
        self.assertIn("fuel margin", fuel.text.lower())
        self.assertNotIn("not available", fuel.text.lower())
        predicted = layer.reply("What does the model predict?", facts, Dialogue())
        self.assertIn("88000", predicted.text)
        self.assertIn("phase4_ridge", predicted.text)
        self.assertIn("zero point four", predicted.text.lower())
        self.assertNotRegex(predicted.text.lower(), r"\b(box|stay out|pit)\b")

    def test_missing_or_stale_model_facts_are_not_available(self) -> None:
        missing = _facts(unknown=["tyre_laps_to_cliff", "fuel_margin_laps"])
        extend = ConversationLayer().reply("Can we extend this stint?", missing, Dialogue())
        self.assertIn("not available", extend.text.lower())
        self.assertNotIn("twelve", extend.text.lower())
        fuel = ConversationLayer().reply("How's my fuel?", missing, Dialogue())
        self.assertNotIn("not available", fuel.text.lower())
        self.assertIn("eight point five", fuel.text.lower())
        self.assertIn("over the distance", fuel.text.lower())
        self.assertNotRegex(fuel.text, r"2\.4")
        margin = ConversationLayer().reply("What's the fuel margin?", missing, Dialogue())
        self.assertIn("not available", margin.text.lower())
        stale = _facts(tyre_laps_to_cliff=Fact(12, "phase5_forecast", False, "laps"))
        stale_line = ConversationLayer().reply("How is tyre life?", stale, Dialogue())
        self.assertIn("not available", stale_line.text.lower())
        self.assertNotIn("twelve", stale_line.text.lower())
        estimated = _facts(tyre_laps_to_cliff=Fact(12, "estimated_from_distance", True, "laps"))
        blocked = ConversationLayer().reply("Tyre life?", estimated, Dialogue())
        self.assertIn("not available", blocked.text.lower())
        self.assertNotIn("twelve", blocked.text.lower())
        empty = ConversationLayer().reply("What does the ridge model predict?", _facts(), Dialogue())
        self.assertIn("not available", empty.text.lower())
        self.assertNotIn("88000", empty.text)

    def test_tyre_status_is_short_and_does_not_volunteer_a_missing_stint(self) -> None:
        race = RaceFacts(
            session_uid="race-a",
            decision_fresh=True,
            action="STAY_OUT",
            reason="early_stint",
            tyre_compound=Fact("medium", "observed_udp", True),
            tyre_wear=Fact(27.5, "observed_udp", True, "pct"),
            tyre_age=Fact(12, "observed_udp", True, "laps"),
        )
        facts = _ReplyFacts(
            ComposedRaceFacts(
                race=race,
                model=ModelFacts(tyre_laps_to_cliff=Fact(12, "phase5_forecast", False, "laps")),
            )
        )
        spoken = ConversationLayer().reply("How are the tyres?", facts, Dialogue())
        low = spoken.text.lower()
        self.assertIn("medium", low)
        self.assertIn("percent wear", low)
        self.assertIn("laps in", low)
        self.assertNotIn("not available", low)
        self.assertNotIn("stint length", low)

    def test_model_facts_do_not_change_the_phase5_call(self) -> None:
        facts = _facts(tyre_laps_to_cliff=Fact(2, "phase5_forecast", True, "laps"))
        spoken = ConversationLayer().reply("Should we box?", facts, Dialogue())
        self.assertEqual(spoken.text, "Stay out. It is early in the stint.")
        self.assertEqual(facts.action, "STAY_OUT")
        self.assertNotIn("two", spoken.text.lower())


if __name__ == "__main__":
    unittest.main()
