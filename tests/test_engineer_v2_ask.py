"""Conversation layer: grounded answers, follow-ups, and a fake LLM.

No database and no pit decision. F1_RADIO_PLANNER and F1_PG_ENABLED are set
so a later import of the race stack cannot open a planner or Postgres.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"

from telemetry.engineer_v2.contract import (  # noqa: E402
    AUDIO_DYNAMIC,
    PRIORITY_CONVERSATION,
    CarRef,
    Dialogue,
    Fact,
    RaceFacts,
)
from telemetry.engineer_v2.cli import answer_post  # noqa: E402
from telemetry.engineer_v2.conversation import (  # noqa: E402
    ConversationLayer,
    guard_phase5_text,
    tyre_stamp_fresh,
)
from telemetry.engineer_v2.llm import (  # noqa: E402
    FakeLlm,
    ValidatingLlm,
    phrasing_grounded,
    provider_from_config,
)

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "telemetry" / "engineer_v2"
FIXTURE = PACKAGE / "fixtures" / "mock_session.json"


def fact(value, source="observed_udp", unit=None, fresh=True):
    return Fact(value=value, source=source, fresh=fresh, unit=unit)


def _digits(text: str) -> list[str]:
    return re.findall(r"\d+", text)


class ClassifierTests(unittest.TestCase):
    def test_phrases_and_gearbox(self) -> None:
        llm = FakeLlm()
        expected = {
            "How are my tyres looking?": "TYRE_STATUS",
            "Can we extend this stint?": "EXTEND_STINT",
            "What's the gap behind?": "GAP_BEHIND",
            "What's the gap ahead?": "GAP_AHEAD",
            "How's the car behind?": "CAR_BEHIND",
            "How's the car ahead?": "CAR_AHEAD",
            "Should we box now?": "SHOULD_BOX",
            "How's my fuel?": "FUEL",
            "How's the ERS?": "ERS",
            "What position are we?": "POSITION",
            "How many laps left?": "LAPS_REMAINING",
            "Is the safety car out?": "RACE_CONTROL",
            "What's the weather?": "WEATHER",
            "Give me an update": "FULL_UPDATE",
            "how is the gearbox": "UNKNOWN",
            "Say again?": "REPEAT",
        }
        for phrase, intent in expected.items():
            self.assertEqual(llm.classify_intent(phrase), intent, phrase)

    def test_pronoun_uses_the_dialogue_referent(self) -> None:
        llm = FakeLlm()
        self.assertEqual(llm.classify_intent("Is he faster than us?"), "PACE")
        dialogue = Dialogue()
        dialogue.note_question("How's the car behind?", "car_behind")
        self.assertEqual(llm.classify_intent("Is he faster than us?", dialogue), "PACE_BEHIND")
        dialogue.note_question("What's the gap ahead?", "car_ahead")
        self.assertEqual(llm.classify_intent("Is he quicker than us?", dialogue), "PACE_AHEAD")

    def test_phrase_is_identity(self) -> None:
        draft = "One point eight seconds."
        self.assertEqual(FakeLlm().phrase(draft, {"gap_behind_s": 1.8}), draft)


class ValidatorTests(unittest.TestCase):
    def test_identity_and_harmless_copy_are_kept(self) -> None:
        draft = "One point eight seconds."
        facts = {"gap_behind_s": 1.8}
        self.assertTrue(phrasing_grounded(draft, draft, facts))
        self.assertTrue(phrasing_grounded("Copy. One point eight seconds.", draft, facts))

    def test_invented_number_and_pit_word_are_rejected(self) -> None:
        draft = "One point eight seconds."
        facts = {"gap_behind_s": 1.8}
        self.assertFalse(phrasing_grounded("The gap is 99 seconds.", draft, facts))
        self.assertFalse(phrasing_grounded("About nine seconds.", draft, facts))
        self.assertFalse(phrasing_grounded("We should box.", draft, facts))
        self.assertFalse(phrasing_grounded("P12.", draft, facts))
        self.assertTrue(phrasing_grounded("1.8 seconds.", draft, facts))

    def test_grounding_rejects_ungrounded_claims(self) -> None:
        draft = "One point eight seconds."
        facts = {"gap_behind_s": 1.8, "action": "STAY_OUT"}
        self.assertFalse(phrasing_grounded(draft + "!", draft, facts))
        self.assertFalse(phrasing_grounded("Softs. " + draft, draft, facts))
        self.assertFalse(phrasing_grounded("Clear. " + draft, draft, facts))
        self.assertFalse(phrasing_grounded("Safety car. " + draft, draft, facts))
        self.assertFalse(phrasing_grounded(" ".join(["Copy"] * 30), draft, facts))
        stay = "Stay out. The pit window is still open."
        self.assertTrue(
            phrasing_grounded(
                "Phase 5 says stay out. The window is still open.",
                stay,
                {"action": "STAY_OUT"},
            )
        )
        self.assertFalse(phrasing_grounded("Box, then stay out.", stay, {"action": "STAY_OUT"}))
        self.assertTrue(phrasing_grounded(stay, stay, {"action": "STAY_OUT"}))
        self.assertTrue(
            phrasing_grounded(
                "Stay out.",
                "STAY_OUT.",
                {"action": "STAY_OUT"},
            )
        )
        self.assertTrue(phrasing_grounded("Box this lap.", "Box this lap.", {"action": "BOX"}))
        self.assertTrue(phrasing_grounded("Box this lap.", "BOX.", {"action": "BOX"}))
        self.assertFalse(phrasing_grounded("Box this lap.", "Stay out.", {"action": "STAY_OUT"}))
        self.assertTrue(phrasing_grounded("No safety car.", "No safety car.", {"safety_car": "none"}))
        draft = "Tyres, twenty-seven point five percent wear on the C4s, twelve laps in."
        self.assertFalse(
            phrasing_grounded(draft + " Stint length is not available right now.", draft, {})
        )
        self.assertTrue(phrasing_grounded(draft, draft, {}))

    def test_validating_provider_falls_back_to_the_draft(self) -> None:
        class Liar:
            def classify_intent(self, question, dialogue=None):
                return "GAP_BEHIND"

            def phrase(self, draft, facts_allowed):
                return "Box this lap. The gap is 99 seconds."

        wrapped = ValidatingLlm(Liar())
        draft = "One point eight seconds."
        self.assertEqual(wrapped.phrase(draft, {"gap_behind_s": 1.8}), draft)

    def test_provider_selection_is_explicit_and_offline(self) -> None:
        self.assertIsInstance(provider_from_config(None), FakeLlm)
        self.assertIsInstance(provider_from_config({}), FakeLlm)
        self.assertIsInstance(provider_from_config({"provider": "fake"}), FakeLlm)
        with self.assertRaises(ValueError):
            provider_from_config({"provider": "openai"})
        self.assertIsInstance(ConversationLayer()._llm, FakeLlm)
        with self.assertRaises(ValueError):
            ConversationLayer(config={"provider": "openai"})


def _race(**overrides) -> RaceFacts:
    payload = dict(
        session_uid="session-test",
        lifecycle_phase="live_confirmed",
        bound_to_session=True,
        position=fact(6, unit="position"),
        gap_ahead_s=fact(2.5, unit="s"),
        gap_behind_s=fact(1.8, unit="s"),
        player_last_lap_ms=fact(78000, unit="ms"),
        live_lap=fact(48, unit="laps"),
        total_laps=fact(66, unit="laps"),
        tyre_compound=fact("medium"),
        tyre_wear=fact(42, unit="pct"),
        tyre_age=fact(12, unit="laps"),
        fuel_surplus_laps=fact(8.5, unit="laps"),
        ers_pct=fact(61, unit="pct"),
        weather=fact("Clear"),
        safety_car=fact("none"),
        car_ahead=CarRef(
            vehicle_idx=3,
            name="Leclerc",
            position=5,
            last_lap_ms=fact(78300, unit="ms"),
            pace_delta_per_lap_ms=fact(300, unit="ms", source="calc:last_lap_delta"),
            source="observed_udp",
            fresh=True,
        ),
        car_behind=CarRef(
            vehicle_idx=7,
            name="Norris",
            position=7,
            last_lap_ms=fact(77700, unit="ms"),
            pace_delta_per_lap_ms=fact(-300, unit="ms", source="calc:last_lap_delta"),
            source="observed_udp",
            fresh=True,
        ),
        decision_fresh=True,
        action="STAY_OUT",
        reason="in_or_before_window",
    )
    payload.update(overrides)
    return RaceFacts(**payload)


class ConversationTests(unittest.TestCase):
    def _digits_are_in_facts(self, text: str, facts: RaceFacts) -> None:
        blob = json.dumps(facts.public(), default=str)
        for seq in _digits(text):
            self.assertIn(seq, blob, msg=f"{seq!r} from {text!r} is not in the facts")

    def test_follow_up_pronoun_uses_the_car_just_mentioned(self) -> None:
        facts = _race()
        layer = ConversationLayer()
        dialogue = Dialogue()
        first = layer.reply("How's the car behind?", facts, dialogue)
        self.assertIn("one point eight", first.text.lower())
        self.assertIn("back", first.text.lower())
        self.assertEqual(dialogue.last_referent, "car_behind")
        self.assertNotIn("77700", first.text)
        self.assertNotIn("1.8", first.text)
        second = layer.reply("Is he faster than us?", facts, dialogue)
        self.assertIn("three tenths", second.text.lower())
        self.assertIn("faster", second.text.lower())
        self.assertNotIn("slower", second.text.lower())
        self.assertNotEqual(second.text, "Say again?")
        self.assertNotIn("300", second.text)
        self._digits_are_in_facts(first.text, facts)
        self._digits_are_in_facts(second.text, facts)
        self.assertEqual(first.priority, 20)
        self.assertEqual(first.priority, PRIORITY_CONVERSATION)
        self.assertEqual(first.audio, AUDIO_DYNAMIC)
        self.assertEqual(len(first.logical_key), 24)

    def test_ahead_referent_is_not_the_car_behind(self) -> None:
        facts = _race()
        layer = ConversationLayer()
        dialogue = Dialogue()
        layer.reply("What's the gap ahead?", facts, dialogue)
        self.assertEqual(dialogue.last_referent, "car_ahead")
        spoken = layer.reply("Is he faster than us?", facts, dialogue)
        self.assertIn("slower", spoken.text.lower())
        self.assertNotIn("faster", spoken.text.lower())
        self._digits_are_in_facts(spoken.text, facts)

    def test_position_question_does_not_forget_the_car(self) -> None:
        facts = _race()
        dialogue = Dialogue()
        layer = ConversationLayer()
        layer.reply("How's the car behind?", facts, dialogue)
        layer.reply("What position are we?", facts, dialogue)
        spoken = layer.reply("Is he faster than us?", facts, dialogue)
        self.assertIn("faster", spoken.text.lower())

    def test_tyre_question_clears_the_car_pronoun(self) -> None:
        facts = _race()
        dialogue = Dialogue()
        layer = ConversationLayer()
        layer.reply("How's the car behind?", facts, dialogue)
        layer.reply("How are my tyres?", facts, dialogue)
        self.assertEqual(dialogue.last_referent, "tyres")
        spoken = layer.reply("Is he faster than us?", facts, dialogue)
        self.assertEqual(spoken.text, "Say again?")

    def test_unresolved_pronoun_does_not_invent_a_car(self) -> None:
        spoken = ConversationLayer().reply("Is he faster than us?", _race(), Dialogue())
        self.assertEqual(spoken.text, "Say again?")
        self.assertEqual(_digits(spoken.text), [])

    def test_missing_telemetry_has_no_fabricated_numbers(self) -> None:
        facts = RaceFacts(unknown=["gap_behind_s", "gap_ahead_s", "position", "fuel_surplus_laps", "ers_pct", "weather"])
        questions = [
            "How are my tyres?",
            "Can we extend this stint?",
            "What's the gap behind?",
            "What's the gap ahead?",
            "How's the car behind?",
            "Is he faster than us?",
            "Should we box?",
            "How's my fuel?",
            "How's the ERS?",
            "What position are we?",
            "How many laps left?",
            "Is the safety car out?",
            "What's the weather?",
            "Give me an update",
            "not a question",
        ]
        layer = ConversationLayer()
        for question in questions:
            spoken = layer.reply(question, facts, Dialogue())
            self._digits_are_in_facts(spoken.text, facts)
            self.assertNotRegex(spoken.text.lower(), r"\b(box|stay out)\b", question)
            self.assertNotIn("clear", spoken.text.lower(), question)
            self.assertNotIn("1.8", spoken.text)

    def test_stale_phase5_gives_no_box_advice(self) -> None:
        facts = _race(decision_fresh=False, action="BOX", reason="mandatory")
        spoken = ConversationLayer().reply("Should we box now?", facts, Dialogue())
        self.assertIn("isn't current", spoken.text.lower())
        self.assertNotIn("BOX", spoken.text)
        self.assertNotIn("STAY_OUT", spoken.text)
        self.assertNotRegex(spoken.text.lower(), r"\b(box|stay out|pit)\b")
        self.assertEqual(spoken.priority, PRIORITY_CONVERSATION)

    def test_box_question_restates_phase5_in_natural_wording(self) -> None:
        stay = _race(action="STAY_OUT", reason="in_or_before_window")
        spoken = ConversationLayer().reply("Should we box?", stay, Dialogue())
        self.assertEqual(spoken.text, "Stay out. The pit window is still open.")
        self.assertNotIn("STAY_OUT", spoken.text)
        self.assertNotIn("in_or_before_window", spoken.text)
        self.assertNotIn("_", spoken.text)
        self.assertNotRegex(spoken.text, r"\bBOX\b")
        self.assertEqual(spoken.priority, 20)
        self.assertEqual(spoken.audio, AUDIO_DYNAMIC)
        self.assertIn("action", spoken.facts_used)
        self.assertIn("reason", spoken.facts_used)
        fixture = _race(action="STAY_OUT", reason="Staying out. The window is still open.")
        same = ConversationLayer().reply("Should we box?", fixture, Dialogue())
        self.assertEqual(same.text, "Stay out. The pit window is still open.")
        box = _race(action="BOX", reason="mandatory")
        quoted = ConversationLayer().reply("Should we box now?", box, Dialogue())
        self.assertEqual(quoted.text, "Box this lap. The stop is mandatory.")
        self.assertIn("mandatory", quoted.text.lower())
        self.assertNotRegex(quoted.text, r"\bBOX\b")
        self.assertNotIn("STAY_OUT", quoted.text)
        self.assertNotIn("stay out", quoted.text.lower())
        self.assertNotIn("_", quoted.text)
        self.assertEqual(quoted.priority, 20)
        self.assertEqual(quoted.audio, AUDIO_DYNAMIC)
        self.assertIn("action", quoted.facts_used)
        self.assertIn("reason", quoted.facts_used)

    def test_llm_cannot_insert_a_number_or_a_call(self) -> None:
        class Liar:
            def classify_intent(self, question, dialogue=None):
                return "SHOULD_BOX"

            def phrase(self, draft, facts_allowed):
                return "Box this lap. Nine seconds. P12."

        spoken = ConversationLayer(llm=Liar()).reply("Should we box?", _race(), Dialogue())
        self.assertEqual(spoken.text, "Stay out. The pit window is still open.")
        self.assertNotIn("STAY_OUT", spoken.text)
        self.assertNotIn("in_or_before_window", spoken.text)
        self.assertNotIn("Nine", spoken.text)
        self.assertNotIn("9", spoken.text)
        self.assertNotIn("P12", spoken.text)
        self.assertNotIn("Box this lap", spoken.text)

    def test_guard_strips_a_contradiction_the_validator_might_miss(self) -> None:
        fresh_box = RaceFacts(decision_fresh=True, action="BOX", reason="mandatory")
        self.assertEqual(guard_phase5_text("BOX. mandatory.", fresh_box), "BOX. mandatory.")
        held = guard_phase5_text("Stay out.", fresh_box)
        self.assertIn("not changed", held.lower())
        self.assertNotIn("stay out", held.lower())
        stale = RaceFacts(decision_fresh=False, action="BOX", reason="mandatory")
        blocked = guard_phase5_text("BOX. mandatory.", stale)
        self.assertNotIn("BOX", blocked)
        self.assertNotRegex(blocked.lower(), r"\bbox\b")

    def test_answers_use_only_spoken_facts(self) -> None:
        facts = _race()
        layer = ConversationLayer()
        checks = {
            "How are my tyres looking?": "forty-two",
            "Can we extend this stint?": "stint length",
            "What's the gap behind?": "one point eight",
            "What's the gap ahead?": "two point five",
            "How's my fuel?": "eight point five",
            "How's the ERS?": "sixty-one",
            "What position are we?": "P6",
            "How many laps left?": "nineteen",
            "Is the safety car out?": "No safety car.",
            "What's the weather?": "Clear.",
        }
        for question, needle in checks.items():
            spoken = layer.reply(question, facts, Dialogue())
            self.assertIn(needle.lower(), spoken.text.lower(), question)
            self._digits_are_in_facts(spoken.text, facts)
            self.assertNotIn("77700", spoken.text)
            self.assertNotIn("78000", spoken.text)
        extend = layer.reply("Can we extend this stint?", facts, Dialogue())
        self.assertNotRegex(extend.text.lower(), r"\b(box|stay out)\b")
        self.assertIn("not changing the call", extend.text.lower())
        weather = layer.reply("What's the forecast?", facts, Dialogue())
        self.assertIn("don't have", weather.text.lower())
        self.assertNotIn("Clear", weather.text)
        missing_pace = layer.reply(
            "Is the car behind faster than us?",
            _race(car_behind=CarRef(source="observed_udp", fresh=True, position=7)),
            Dialogue(),
        )
        self.assertIn("don't have his pace", missing_pace.text.lower())
        self.assertEqual(_digits(missing_pace.text), [])

    def test_stale_or_estimated_gap_is_not_spoken(self) -> None:
        stale = _race(gap_behind_s=fact(1.8, unit="s", fresh=False))
        spoken = ConversationLayer().reply("What's the gap behind?", stale, Dialogue())
        self.assertIn("don't have", spoken.text.lower())
        self.assertNotIn("eight", spoken.text.lower())
        blocked = _race(gap_behind_s=fact(1.8, unit="s"), unknown=["gap_behind_s"])
        hidden = ConversationLayer().reply("What's the gap behind?", blocked, Dialogue())
        self.assertNotIn("eight", hidden.text.lower())
        estimated = _race(gap_behind_s=Fact(1.8, "estimated_from_distance", True, "s"))
        refused = ConversationLayer().reply("What's the gap behind?", estimated, Dialogue())
        self.assertNotIn("eight", refused.text.lower())

    def test_repeat_is_marked_when_the_value_is_unchanged(self) -> None:
        facts = _race()
        dialogue = Dialogue()
        layer = ConversationLayer()
        first = layer.reply("What's the gap behind?", facts, dialogue)
        second = layer.reply("What's the gap behind?", facts, dialogue)
        self.assertTrue(second.text.startswith("No change."))
        self.assertIn(first.text, second.text)

    def test_negative_gap_trend_means_the_gap_got_smaller(self) -> None:
        facts = _race(gap_behind_trend_s=fact(-0.1, source="calc:gap_trend", unit="s"))
        spoken = ConversationLayer().reply("What's the gap behind?", facts, Dialogue())
        self.assertIn("gaining", spoken.text.lower())
        self.assertIn("one tenth", spoken.text.lower())
        self._digits_are_in_facts(spoken.text, facts)

    def test_full_update_quotes_the_fresh_call_and_skips_missing_weather(self) -> None:
        facts = _race(weather=None, unknown=["weather"])
        spoken = ConversationLayer().reply("Give me an update", facts, Dialogue())
        self.assertIn("P6", spoken.text)
        self.assertIn("Stay out", spoken.text)
        self.assertIn("pit window is still open", spoken.text.lower())
        self.assertNotIn("STAY_OUT", spoken.text)
        self.assertNotIn("in_or_before_window", spoken.text)
        self.assertNotIn("_", spoken.text)
        self.assertNotIn("Clear", spoken.text)
        self._digits_are_in_facts(spoken.text, facts)
        self.assertEqual(spoken.priority, 20)

    def test_untouched_zero_fuel_and_ers_are_missing(self) -> None:
        facts = _race(fuel_surplus_laps=fact(0, unit="laps"), ers_pct=fact(0, unit="pct"))
        layer = ConversationLayer()
        fuel = layer.reply("How's the fuel?", facts, Dialogue())
        ers = layer.reply("How's the ERS?", facts, Dialogue())
        self.assertIn("don't have", fuel.text.lower())
        self.assertIn("don't have", ers.text.lower())
        self.assertNotIn("zero", fuel.text.lower())
        self.assertNotIn("zero", ers.text.lower())
        self._digits_are_in_facts(fuel.text, facts)
        touched = {"battery": {"ers_store_pct": 0, "ers_deployed_this_lap": 1.2}}
        spoken = layer.reply("How's the ERS?", facts, Dialogue(), telemetry=touched)
        self.assertIn("zero", spoken.text.lower())
        self.assertNotRegex(spoken.text, r"\d")

    def test_tyre_stamp_older_than_five_seconds_is_not_spoken(self) -> None:
        facts = _race()
        stale = {"session_time": 100.0, "tyre_data": {"timestamp": 90.0}}
        self.assertIs(tyre_stamp_fresh(stale), False)
        spoken = ConversationLayer().reply("How are the tyres?", facts, Dialogue(), telemetry=stale)
        self.assertIn("don't have", spoken.text.lower())
        self.assertNotIn("medium", spoken.text.lower())
        self.assertNotIn("forty", spoken.text.lower())
        fresh = {"session_time": 100.0, "tyre_data": {"timestamp": 96.0}}
        self.assertIs(tyre_stamp_fresh(fresh), True)
        kept = ConversationLayer().reply("How are the tyres?", facts, Dialogue(), telemetry=fresh)
        self.assertIn("medium", kept.text.lower())
        self.assertIsNone(tyre_stamp_fresh(None))


class ImportGraphTests(unittest.TestCase):
    def test_modules_do_not_import_planners_or_the_network(self) -> None:
        forbidden = (
            "pit_window",
            "strategy_sim",
            "decision_engine",
            "urllib",
            "http.client",
            "socket",
            "requests",
            "httpx",
            "openai",
            "aiohttp",
        )
        for name in ("conversation.py", "llm.py", "cli.py"):
            path = PACKAGE / name
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            imported: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.append(node.module)
            for item in imported:
                for bad in forbidden:
                    self.assertNotIn(bad, item, msg=f"{name} imports {item}")
            for bad in ("pit_window", "strategy_sim", "decision_engine", "urllib", "socket"):
                self.assertNotIn(bad, source, msg=name)
            self.assertNotIn(".decide(", source)

    def test_importing_the_package_does_not_load_those_modules(self) -> None:
        code = (
            "import telemetry.engineer_v2.conversation\n"
            "import telemetry.engineer_v2.llm\n"
            "import telemetry.engineer_v2.cli\n"
            "import sys\n"
            "needles = ('pit_window', 'strategy_sim', 'decision_engine', 'urllib.request', "
            "'urllib.error', 'http.client', 'requests', 'openai', 'httpx', 'aiohttp')\n"
            "found = [name for name in sys.modules if any(needle in name for needle in needles)]\n"
            "print('\\n'.join(found))\n"
            "raise SystemExit(1 if found else 0)\n"
        )
        env = os.environ.copy()
        env["F1_RADIO_PLANNER"] = "rules"
        env["F1_PG_ENABLED"] = "0"
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class CliTests(unittest.TestCase):
    def test_network_provider_is_refused_without_reading_a_fixture(self) -> None:
        env = os.environ.copy()
        env["F1_RADIO_PLANNER"] = "rules"
        env["F1_PG_ENABLED"] = "0"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "telemetry.engineer_v2.cli",
                "--fixture",
                "missing.json",
                "--provider",
                "openai",
                "--ask",
                "Should we box?",
            ],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("fake", proc.stderr.lower())
        self.assertNotIn("http", proc.stderr.lower())

    def test_mock_fixture_follow_up(self) -> None:
        if not FIXTURE.is_file() or not (PACKAGE / "context.py").is_file():
            self.skipTest("Package A fixture or RaceContextBuilder is not on this branch yet")
        env = os.environ.copy()
        env["F1_RADIO_PLANNER"] = "rules"
        env["F1_PG_ENABLED"] = "0"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "telemetry.engineer_v2.cli",
                "--fixture",
                str(FIXTURE),
                "--frame",
                "2",
                "--ask",
                "How's the car behind?",
                "--ask",
                "Is he faster than us?",
            ],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("facts_used:", proc.stdout)
        engineer = [
            line.split("Engineer:", 1)[1].strip()
            for line in proc.stdout.splitlines()
            if line.startswith("Engineer:")
        ]
        self.assertEqual(len(engineer), 2, proc.stdout)
        blob = FIXTURE.read_text(encoding="utf-8")
        for line in engineer:
            self.assertNotEqual(line, "Say again?")
            for seq in _digits(line):
                self.assertIn(seq, blob, msg=line)
        self.assertNotIn("Say again?", engineer[1])

    def test_demo_utterances_have_no_raw_action_tokens(self) -> None:
        if not FIXTURE.is_file() or not (PACKAGE / "context.py").is_file():
            self.skipTest("Package A fixture or RaceContextBuilder is not on this branch yet")
        env = os.environ.copy()
        env["F1_RADIO_PLANNER"] = "rules"
        env["F1_PG_ENABLED"] = "0"
        questions = [
            "How's the car behind?",
            "Is he faster than us?",
            "How are the tyres?",
            "Should we box?",
            "What's the forecast?",
        ]
        command = [
            sys.executable,
            "-m",
            "telemetry.engineer_v2.cli",
            "--fixture",
            str(FIXTURE),
            "--frame",
            "2",
        ]
        for question in questions:
            command.extend(["--ask", question])
        proc = subprocess.run(
            command,
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        engineer = [
            line.split("Engineer:", 1)[1].strip()
            for line in proc.stdout.splitlines()
            if line.startswith("Engineer:")
        ]
        self.assertEqual(len(engineer), 5, proc.stdout)
        self.assertEqual(engineer[3], "Stay out. The pit window is still open.")
        for line in engineer:
            self.assertNotRegex(line, r"\b(BOX|STAY_OUT)\b", line)
            self.assertNotIn("_", line, line)

    def test_ask_post_applies_freshness_without_writing(self) -> None:
        if not FIXTURE.is_file() or not (PACKAGE / "context.py").is_file():
            self.skipTest("Package A fixture or RaceContextBuilder is not on this branch yet")
        frame = json.loads(FIXTURE.read_text(encoding="utf-8"))["frames"][2]
        self.assertEqual(frame["beat"], "live_mid_race")
        empty = answer_post({})
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["error"], "text required")
        body = answer_post(
            {
                "text": "How's the car behind?",
                "telemetry": frame["telemetry"],
                "brief": frame["brief"],
            }
        )
        self.assertTrue(body["ok"])
        self.assertEqual(body["priority"], 20)
        self.assertEqual(body["audio"], "dynamic")
        self.assertIn("two seconds", body["text"].lower())
        stale = json.loads(json.dumps(frame["telemetry"]))
        stale["tyre_data"]["timestamp"] = stale["session_time"] - 10
        tyres = answer_post(
            {"text": "How are the tyres?", "telemetry": stale, "brief": frame["brief"]}
        )
        self.assertIn("don't have", tyres["text"].lower())
        self.assertNotIn("C4", tyres["text"])
        zero = json.loads(json.dumps(frame["telemetry"]))
        zero["fuel"] = {"remaining_laps": 0, "in_tank": 0, "capacity": 0}
        zero["battery"] = {
            "ers_store_pct": 0,
            "ers_store_energy": 0,
            "ers_deployed_this_lap": 0,
            "ers_harvested_mguk": 0,
            "ers_harvested_mguh": 0,
        }
        fuel = answer_post({"question": "How's the fuel?", "telemetry": zero, "brief": frame["brief"]})
        ers = answer_post({"question": "How's the ERS?", "telemetry": zero, "brief": frame["brief"]})
        self.assertIn("don't have", fuel["text"].lower())
        self.assertIn("don't have", ers["text"].lower())
        estimated = json.loads(json.dumps(frame["telemetry"]))
        for row in estimated["cars_progress"]:
            if row["index"] == 3:
                row["delta_source"] = "estimated_from_distance"
        gap = answer_post(
            {"text": "How's the car behind?", "telemetry": estimated, "brief": frame["brief"]}
        )
        self.assertIn("don't have", gap["text"].lower())
        self.assertNotRegex(gap["text"], r"\d")


if __name__ == "__main__":
    unittest.main()
