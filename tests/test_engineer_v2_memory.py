"""Conversation memory: four-way class, references, and session files.

No database and no pit decision. The provider is FakeLlm. F1_RADIO_PLANNER
and F1_PG_ENABLED stay on the safe settings so an import cannot open a
planner or Postgres.
"""
from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"

from telemetry.engineer_v2.contract import CarRef, Dialogue, Fact, RaceFacts  # noqa: E402
from telemetry.engineer_v2.llm import CAR_BEHIND, FakeLlm, PACE_BEHIND, TYRE_STATUS  # noqa: E402
from telemetry.engineer_v2.memory import (  # noqa: E402
    CLASS_CONCERN,
    CLASS_INSTRUCTION,
    CLASS_QUESTION,
    CLASS_SUGGESTION,
    ConversationMemory,
    acknowledge_concern,
    classify_turn,
    default_log_root,
    is_confirmation,
    resolve_reference,
    rules_classify,
)

ROOT = Path(__file__).resolve().parents[1]


def fact(value, source="observed_udp", unit=None, fresh=True):
    return Fact(value=value, source=source, fresh=fresh, unit=unit)


def _facts(**overrides) -> RaceFacts:
    facts = RaceFacts(
        session_uid="race-a",
        decision_fresh=True,
        action="STAY_OUT",
        reason="early_stint",
        live_lap=fact(19, unit="laps"),
        completed_lap=fact(18, unit="laps"),
        total_laps=fact(71, unit="laps"),
        tyre_wear=fact(
            {"rl": 70.0, "rr": 74.0, "fl": 40.0, "fr": 42.0, "slope_ms_per_lap": 40.0},
            unit="pct",
        ),
        player_last_lap_ms=fact(90000, unit="ms"),
        gap_behind_s=fact(1.2, unit="s"),
        car_behind=CarRef(
            vehicle_idx=2,
            name="Norris",
            position=4,
            last_lap_ms=fact(88000, unit="ms"),
            fresh=True,
            source="observed",
        ),
    )
    for name, value in overrides.items():
        setattr(facts, name, value)
    return facts


class _Flip:
    def classify_turn(self, text: str, memory: object = None) -> str:
        del text, memory
        return "instruction"


class _Boom:
    def classify_turn(self, text: str, memory: object = None) -> str:
        del text, memory
        raise RuntimeError("classifier down")


class ClassifierTests(unittest.TestCase):
    def test_each_class_is_routed_by_the_rules(self) -> None:
        expected = {
            "Mate, these tyres are starting to go.": CLASS_CONCERN,
            "The rears feel gone.": CLASS_CONCERN,
            "How's the car behind?": CLASS_QUESTION,
            "Should we box?": CLASS_QUESTION,
            "Can we extend this stint?": CLASS_QUESTION,
            "What if we box now?": CLASS_SUGGESTION,
            "Maybe we should extend.": CLASS_SUGGESTION,
            "Box now.": CLASS_INSTRUCTION,
            "Box in 3.": CLASS_INSTRUCTION,
            "Alright, let's extend.": CLASS_INSTRUCTION,
            "Two-stop.": CLASS_INSTRUCTION,
            "Yes.": CLASS_INSTRUCTION,
            "Confirm.": CLASS_INSTRUCTION,
        }
        for phrase, turn_class in expected.items():
            self.assertEqual(rules_classify(phrase), turn_class, phrase)

    def test_concern_is_not_an_instruction(self) -> None:
        for phrase in (
            "Mate, these tyres are starting to go.",
            "These tyres are starting to go",
            "The rears feel gone.",
        ):
            self.assertEqual(rules_classify(phrase), CLASS_CONCERN, phrase)
            self.assertNotEqual(rules_classify(phrase), CLASS_INSTRUCTION, phrase)
            self.assertFalse(is_confirmation(phrase), phrase)

    def test_injected_classifier_cannot_override_a_rules_match(self) -> None:
        phrase = "Mate, these tyres are starting to go."
        self.assertEqual(classify_turn(phrase, classifier=_Flip()), CLASS_CONCERN)

    def test_injected_classifier_labels_only_a_residual_question(self) -> None:
        self.assertEqual(rules_classify("hello there"), CLASS_QUESTION)
        self.assertEqual(classify_turn("hello there", classifier=_Flip()), CLASS_INSTRUCTION)

    def test_injected_classifier_failure_keeps_the_rules(self) -> None:
        self.assertEqual(classify_turn("hello there", classifier=_Boom()), CLASS_QUESTION)
        self.assertEqual(classify_turn("Box now.", classifier=_Boom()), CLASS_INSTRUCTION)

    def test_yes_is_an_explicit_confirmation(self) -> None:
        for phrase in ("yes", "Yes.", "confirm", "yes, confirm", "yes do that", "do it"):
            self.assertTrue(is_confirmation(phrase), phrase)
        self.assertFalse(is_confirmation("yes let's extend"))
        self.assertFalse(is_confirmation("Alright, let's extend."))


class ConcernTests(unittest.TestCase):
    def test_fresh_rear_fact_grounds_the_acknowledgement(self) -> None:
        text, quoted = acknowledge_concern(_facts())
        self.assertEqual(
            text,
            "Copy. We're losing pace on the rears. "
            "The current strategy still favors staying out, but I'll keep an eye on it.",
        )
        self.assertIn(("tyre_wear", _facts().tyre_wear.value), quoted)
        self.assertIn(("action", "STAY_OUT"), quoted)
        self.assertNotIn("box now", text.lower())

    def test_missing_or_stale_fact_does_not_claim_pace(self) -> None:
        missing, quoted = acknowledge_concern(_facts(tyre_wear=None))
        self.assertNotIn("losing pace", missing.lower())
        self.assertIn("don't have a fresh rear pace or wear figure", missing)
        self.assertIn("staying out", missing.lower())
        self.assertNotIn("tyre_wear", [name for name, _ in quoted])

        stale_fact = fact({"rl": 80}, fresh=False)
        stale, _ = acknowledge_concern(_facts(tyre_wear=stale_fact))
        self.assertNotIn("losing pace", stale.lower())

        fronts, _ = acknowledge_concern(_facts(tyre_wear=fact({"fl": 80, "fr": 82})))
        self.assertNotIn("losing pace", fronts.lower())

    def test_stale_call_is_not_quoted_as_current(self) -> None:
        text, quoted = acknowledge_concern(_facts(decision_fresh=False))
        self.assertIn("Copy. We're losing pace on the rears.", text)
        self.assertIn("The call isn't current.", text)
        self.assertNotIn("staying out", text.lower())
        self.assertNotIn("BOX", text)
        self.assertIn(("decision_fresh", False), quoted)
        self.assertNotIn("action", [name for name, _ in quoted])

    def test_respond_routes_a_concern_away_from_proposals(self) -> None:
        import telemetry.engineer_v2.proposals as proposals

        def _boom(*_args, **_kwargs):
            raise AssertionError("a concern must not be evaluated")

        facts = _facts()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            proposals, "evaluate_proposal", _boom
        ), mock.patch.object(proposals, "speak_proposal", _boom):
            memory = ConversationMemory("race-a", root=Path(tmp), load=False)
            turn = memory.respond("Mate, these tyres are starting to go.", facts)
        self.assertEqual(turn.turn_class, CLASS_CONCERN)
        self.assertEqual(turn.intent, TYRE_STATUS)
        self.assertEqual(turn.route, "concern")
        self.assertEqual(turn.last_referent, "tyres")
        self.assertIsNone(turn.delta_s)
        self.assertEqual(facts.action, "STAY_OUT")
        self.assertEqual(memory.confirmed, [])


class ReferenceTests(unittest.TestCase):
    def test_he_that_box_and_the_rears(self) -> None:
        facts = _facts()
        with tempfile.TemporaryDirectory() as tmp:
            memory = ConversationMemory("race-a", root=Path(tmp), load=False, llm=FakeLlm())
            behind = memory.respond("How's the car behind?", facts)
            self.assertEqual(behind.turn_class, CLASS_QUESTION)
            self.assertEqual(behind.intent, CAR_BEHIND)
            self.assertEqual(behind.route, "conversation")
            self.assertEqual(behind.last_referent, "car_behind")
            self.assertEqual(memory.dialogue.last_referent, "car_behind")

            faster = memory.respond("Is he faster than us?", facts)
            self.assertEqual(faster.resolution.referent, "car_behind")
            self.assertEqual(faster.resolution.source, "pronoun")
            self.assertEqual(faster.resolution.token, "he")
            self.assertEqual(faster.intent, PACE_BEHIND)
            self.assertIn("faster", faster.spoken.lower())

            rears = memory.respond("How are the rears?", facts)
            self.assertEqual(rears.turn_class, CLASS_QUESTION)
            self.assertEqual(rears.resolution.referent, "tyres")
            self.assertEqual(rears.resolution.source, "explicit")
            self.assertEqual(rears.intent, TYRE_STATUS)
            self.assertIn("wear", rears.spoken.lower())

            suggestion = memory.respond("What if we box now?", facts)
            self.assertEqual(suggestion.turn_class, CLASS_SUGGESTION)
            self.assertEqual(suggestion.resolution.referent, "pit")
            self.assertEqual(suggestion.route, "proposal")
            self.assertIsNone(suggestion.delta_s)
            self.assertIn("published plan", suggestion.spoken.lower())

            follow = memory.respond("What about that?", facts)
            self.assertEqual(follow.resolution.source, "that")
            self.assertEqual(follow.resolution.referent, "pit")
            self.assertTrue(follow.resolution.binds_proposal)
            self.assertEqual(follow.route, "proposal_followup")
            self.assertEqual(facts.action, "STAY_OUT")

    def test_he_does_not_bind_to_the_tyres(self) -> None:
        dialogue = Dialogue()
        dialogue.note_question("the rears feel gone", "tyres")
        resolved = resolve_reference("Is he faster?", dialogue, None)
        self.assertEqual(resolved.source, "unresolved")
        self.assertIsNone(resolved.referent)
        self.assertEqual(resolved.token, "he")


class FeedAndSessionTests(unittest.TestCase):
    def test_feed_rows_are_stored_on_the_turn(self) -> None:
        rows = [
            {"event_id": "e1", "kind": "lap_radio", "text": "Stay out.", "playback": "played"},
            {"event_id": "e2", "kind": "damage", "text": "Front wing.", "playback": "queued"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            memory = ConversationMemory("race-a", root=Path(tmp), load=False)
            turn = memory.respond("How's the car behind?", _facts(), feed=rows)
        self.assertEqual([(row.event_id, row.kind, row.text, row.playback) for row in turn.feed], [
            ("e1", "lap_radio", "Stay out.", "played"),
            ("e2", "damage", "Front wing.", "queued"),
        ])
        self.assertEqual(turn.facts_quoted[0][0], "gap_behind_s")

    def test_feed_keeps_the_last_eight(self) -> None:
        rows = [
            {"event_id": f"e{index}", "kind": "info", "text": str(index), "playback": "played"}
            for index in range(9)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            memory = ConversationMemory("race-a", root=Path(tmp), load=False)
            turn = memory.respond("How's the car behind?", _facts(), feed=rows)
        self.assertEqual([row.event_id for row in turn.feed], [f"e{index}" for index in range(1, 9)])

    def test_persists_per_session_and_resets_on_a_new_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            memory = ConversationMemory("race-a", root=root, load=False, llm=FakeLlm())
            first = memory.respond(
                "Mate, these tyres are starting to go.",
                _facts(),
                feed=[{"event_id": "radio-1", "kind": "tyres", "text": "Wear.", "playback": "played"}],
            )
            self.assertTrue((root / ".gitignore").is_file())
            self.assertIn("*", (root / ".gitignore").read_text(encoding="utf-8"))
            path = memory.path()
            self.assertTrue(path.is_file())
            self.assertIn("race-a", str(path))
            blob = path.read_text(encoding="utf-8")
            self.assertNotIn("OPENAI", blob)
            self.assertNotIn("api_key", blob.lower())

            restored = ConversationMemory("race-a", root=root, llm=FakeLlm())
            self.assertEqual(restored.turns[0].turn_class, CLASS_CONCERN)
            self.assertEqual(restored.turns[0].intent, TYRE_STATUS)
            self.assertEqual(restored.dialogue.last_referent, "tyres")
            self.assertEqual(restored.turns[0].facts_quoted[0][0], "tyre_wear")
            self.assertEqual(restored.turns[0].feed[0].event_id, "radio-1")
            self.assertEqual(restored.turns[0].feed[0].playback, "played")
            self.assertIn("losing pace on the rears", restored.turns[0].spoken)

            restored.respond("How's the car behind?", _facts(session_uid="race-b"))
            self.assertEqual(restored.session_uid, "race-b")
            self.assertEqual(len(restored.turns), 1)
            self.assertEqual(restored.turns[0].intent, CAR_BEHIND)
            self.assertEqual(restored.confirmed, [])
            again = ConversationMemory("race-a", root=root)
            self.assertEqual(len(again.turns), 1)
            self.assertEqual(again.turns[0].spoken, first.spoken)
            self.assertEqual(again.dialogue.last_referent, "tyres")

    def test_default_log_root_is_under_logs(self) -> None:
        root = default_log_root()
        self.assertEqual(root, ROOT / "logs" / "engineer_v2")


class SourceTests(unittest.TestCase):
    def test_memory_does_not_call_the_pit_authority(self) -> None:
        text = (ROOT / "telemetry" / "engineer_v2" / "memory.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"strategy_for\s*\(", text))
        self.assertIsNone(re.search(r"\.decide\s*\(", text))
        self.assertIsNone(re.search(r"\bsimulate\s*\(", text))
        self.assertNotIn("action =", text)


if __name__ == "__main__":
    unittest.main()
