"""Driver proposals speak only the comparison the evaluator computed.

No database and no pit decision. Confirmation is a record on memory.
Brief action is never written. F1_RADIO_PLANNER and F1_PG_ENABLED stay on
the safe settings.
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"

from telemetry.engineer_v2.contract import Fact, RaceFacts  # noqa: E402
from telemetry.engineer_v2.memory import ConversationMemory  # noqa: E402
from telemetry.engineer_v2.proposals import (  # noqa: E402
    FUTURE_STRATEGY_HOOK,
    parse_proposal,
    respond_proposal,
)
from telemetry.voice_talkback.context import RaceContext  # noqa: E402
from telemetry.voice_talkback.counterfactual import evaluate_proposal  # noqa: E402

_PHASE = re.compile(r"phase\s+5", re.I)
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_TRACK = "The current model favors staying out. Boxing now would likely cost us track position."
_EXTEND = "Understood. We'll stay on the current plan."
_ROOT = Path(__file__).resolve().parents[1]


def fact(value, source="observed_udp", unit=None, fresh=True):
    return Fact(value=value, source=source, fresh=fresh, unit=unit)


def _facts(**overrides) -> RaceFacts:
    facts = RaceFacts(
        session_uid="race-a",
        decision_fresh=True,
        action="STAY_OUT",
        reason="early_stint",
        target_lap=40,
        live_lap=fact(19, unit="laps"),
        completed_lap=fact(18, unit="laps"),
        total_laps=fact(71, unit="laps"),
        tyre_wear=fact(
            {"rl": 70.0, "rr": 74.0, "fl": 40.0, "fr": 42.0, "slope_ms_per_lap": 40.0},
            unit="pct",
        ),
    )
    for name, value in overrides.items():
        setattr(facts, name, value)
    return facts


def _basis(**overrides) -> dict:
    basis = {
        "lap": 18,
        "total_laps": 71,
        "anchor_ms": 90000.0,
        "anchor_age": 8.0,
        "tyre_age_at_start": 10.0,
        "slope_ms_per_lap": 0.0,
        "wear_end_pct": 20.0,
        "wear_rate_pct": 0.4,
        "current_compound": 17,
        "pit_loss_ms": 20000.0,
        "pit_loss_source": "circuit",
        "min_stint_laps": 3,
        "compound_rule": "compound_change_not_required",
        "model_version": "phase5_v2",
        "models": {"17": {"fresh_ms": 95000.0, "slope_ms": 10.0, "wear_rate_pct": 0.5}},
        "tyre_labels": {"17": "mediums"},
        "damage_unrepaired_ms": 0.0,
        "damage_repaired_ms": 0.0,
        "repair_ms": 0.0,
    }
    basis.update(overrides)
    return basis


def _fast_basis() -> dict:
    """The checked talkback basis: an early stop is faster than lap 35."""
    return _basis(
        slope_ms_per_lap=80.0,
        wear_end_pct=25.0,
        wear_rate_pct=1.5,
        models={"17": {"fresh_ms": 88000.0, "slope_ms": 40.0, "wear_rate_pct": 1.2}},
    )


def _context(basis: dict, *, target: int = 40, fresh: bool = True, action: str = "STAY_OUT") -> RaceContext:
    strategy = {
        "available": True,
        "plan": f"lap {target} mediums",
        "target_lap": target,
        "pit_window": {"first_lap": 30, "last_lap": 50},
        "recommended_tyre": "mediums",
        "total_laps": 71,
        "cost_basis": basis,
    }
    return RaceContext(
        session_uid="race-a",
        live_lap=19,
        completed_lap=18,
        total_laps=71,
        decision_fresh=fresh,
        action=action,
        strategy=strategy,
    )


def _allowed_numbers(evaluation, driver_text: str) -> set[str]:
    allowed = {token for token in _NUMBER.findall(driver_text)}

    def walk(value) -> None:
        if isinstance(value, bool) or value is None:
            return
        if isinstance(value, (int, float)):
            number = float(value)
            allowed.add(str(value))
            allowed.add(f"{number:.1f}")
            allowed.add(f"{abs(number):.1f}")
            allowed.add(f"{number:.3f}")
            allowed.add(f"{abs(number):.3f}")
            if number.is_integer():
                allowed.add(str(int(abs(number))))
                allowed.add(str(int(number)))
            return
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)

    walk(evaluation)
    return allowed


def _assert_no_invented_number(test: unittest.TestCase, text: str, evaluation, driver_text: str = "") -> None:
    measured = _PHASE.sub("phase five", text)
    allowed = _allowed_numbers(evaluation, driver_text)
    for token in _NUMBER.findall(measured):
        test.assertIn(token, allowed, f"{token} is not in the evaluator output: {text}")


class OwnerDialogueTests(unittest.TestCase):
    def test_tyres_then_box_now_then_extend(self) -> None:
        facts = _facts()
        brief = {"action": facts.action, "target_lap": facts.target_lap}
        brief_before = copy.deepcopy(brief)
        ctx = _context(_basis(), target=40)
        strategy_before = json.dumps(ctx.strategy, sort_keys=True)
        with tempfile.TemporaryDirectory() as tmp:
            memory = ConversationMemory("race-a", root=Path(tmp), load=False)
            concern = memory.respond("Mate, these tyres are starting to go.", facts, ctx=ctx)
            self.assertEqual(concern.turn_class, "concern")
            self.assertEqual(concern.route, "concern")
            self.assertEqual(
                concern.spoken,
                "Copy. We're losing pace on the rears. "
                "The current strategy still favors staying out, but I'll keep an eye on it.",
            )
            self.assertIsNone(concern.delta_s)

            suggestion = memory.respond("What if we box now?", facts, ctx=ctx)
            direct = evaluate_proposal(ctx, 19)
            self.assertEqual(suggestion.turn_class, "suggestion")
            self.assertEqual(suggestion.route, "proposal")
            self.assertIn(_TRACK, suggestion.spoken)
            self.assertEqual(suggestion.evaluation["status"], "evaluated")
            self.assertEqual(suggestion.evaluation["preferred"], "baseline")
            self.assertEqual(suggestion.delta_s, direct["delta_s"])
            self.assertGreater(suggestion.delta_s, 0)
            self.assertFalse(suggestion.asked_confirmation)
            self.assertEqual(memory.confirmed, [])
            self.assertIsNone(memory.pending)
            _assert_no_invented_number(self, suggestion.spoken, suggestion.evaluation, "What if we box now?")

            extend = memory.respond("Alright, let's extend.", facts, ctx=ctx)
            self.assertEqual(extend.turn_class, "instruction")
            self.assertEqual(extend.spoken, _EXTEND)
            self.assertIsNone(extend.delta_s)
            self.assertIsNone(extend.evaluation)
            self.assertFalse(_NUMBER.search(_PHASE.sub("phase five", extend.spoken)))
            self.assertEqual(memory.confirmed, [])

        self.assertEqual(facts.action, "STAY_OUT")
        self.assertEqual(facts.decision_fresh, True)
        self.assertEqual(ctx.action, "STAY_OUT")
        self.assertEqual(json.dumps(ctx.strategy, sort_keys=True), strategy_before)
        self.assertEqual(brief, brief_before)


class RoutingTests(unittest.TestCase):
    def test_shapes_and_the_track_position_line(self) -> None:
        self.assertEqual(parse_proposal("box now")["kind"], "box_now")
        self.assertEqual(parse_proposal("box in 3")["offset"], 3)
        self.assertEqual(parse_proposal("box in three")["offset"], 3)
        self.assertTrue(parse_proposal("let's extend")["extend"])
        self.assertEqual(parse_proposal("two-stop")["kind"], "two_stop")
        self.assertIsNone(parse_proposal("yes"))
        self.assertIsNone(parse_proposal("how's the car behind?"))

        slow = respond_proposal(parse_proposal("What if we box now?"), "What if we box now?", _facts(), _context(_basis()))
        self.assertIn(_TRACK, slow.text)
        self.assertFalse(slow.asked_confirmation)
        self.assertIsNone(slow.pending)

        fast_ctx = _context(_fast_basis(), target=35)
        fast = respond_proposal(parse_proposal("box now"), "box now", _facts(target_lap=35), fast_ctx)
        direct = evaluate_proposal(fast_ctx, 19)
        self.assertEqual(fast.evaluation["preferred"], "candidate")
        self.assertEqual(fast.delta_s, direct["delta_s"])
        self.assertLess(fast.delta_s, 0)
        self.assertNotIn("track position", fast.text.lower())
        self.assertTrue(fast.asked_confirmation)
        self.assertIn("Phase 5", fast.text)
        _assert_no_invented_number(self, fast.text, fast.evaluation, "box now")

    def test_box_in_three_uses_the_live_lap(self) -> None:
        ctx = _context(_fast_basis(), target=35)
        speech = respond_proposal(parse_proposal("box in 3"), "box in 3", _facts(target_lap=35), ctx)
        direct = evaluate_proposal(ctx, 22)
        self.assertEqual(speech.evaluation["requested_lap"], 22)
        self.assertEqual(speech.delta_s, direct["delta_s"])
        _assert_no_invented_number(self, speech.text, speech.evaluation, "box in 3")

    def test_two_stop_on_a_named_lap_uses_the_evaluator(self) -> None:
        ctx = _context(_fast_basis(), target=35)
        speech = respond_proposal(
            parse_proposal("two-stop on lap 21"),
            "two-stop on lap 21",
            _facts(target_lap=35),
            ctx,
        )
        direct = evaluate_proposal(ctx, 21, two_stop=True)
        self.assertEqual(speech.evaluation["requested_lap"], 21)
        self.assertTrue(speech.evaluation["candidate"]["pit_laps"][1] != speech.evaluation["candidate"]["pit_laps"][0])
        self.assertEqual(speech.delta_s, direct["delta_s"])
        self.assertTrue(speech.asked_confirmation)
        self.assertNotIn("track position", speech.text.lower())
        _assert_no_invented_number(self, speech.text, speech.evaluation, "two-stop on lap 21")

    def test_an_instruction_that_is_not_a_proposal_does_not_change_the_plan(self) -> None:
        facts = _facts()
        with tempfile.TemporaryDirectory() as tmp:
            memory = ConversationMemory("race-a", root=Path(tmp), load=False)
            turn = memory.respond("let's push", facts)
        self.assertEqual(turn.turn_class, "instruction")
        self.assertEqual(turn.route, "held")
        self.assertIsNone(turn.delta_s)
        self.assertEqual(memory.confirmed, [])
        self.assertIn("Phase 5", turn.spoken)
        self.assertEqual(facts.action, "STAY_OUT")

    def test_two_stop_without_a_lap_does_not_invent_one(self) -> None:
        with mock.patch("telemetry.engineer_v2.proposals.evaluate_proposal") as evaluate, mock.patch(
            "telemetry.engineer_v2.proposals.speak_proposal"
        ) as speak:
            speech = respond_proposal(parse_proposal("two-stop"), "two-stop", _facts(), _context(_basis()))
        evaluate.assert_not_called()
        speak.assert_not_called()
        self.assertIsNone(speech.delta_s)
        self.assertIn("first stop lap", speech.text)
        self.assertFalse(_NUMBER.search(speech.text))

    def test_box_in_without_a_live_lap_does_not_invent_one(self) -> None:
        facts = _facts(live_lap=None, completed_lap=None)
        ctx = _context(_basis())
        ctx.live_lap = None
        ctx.completed_lap = None
        with mock.patch("telemetry.engineer_v2.proposals.evaluate_proposal") as evaluate:
            speech = respond_proposal(parse_proposal("box in 3"), "box in 3", facts, ctx)
        evaluate.assert_not_called()
        self.assertIsNone(speech.delta_s)
        self.assertIn("don't have the live lap", speech.text)
        _assert_no_invented_number(self, speech.text, None, "box in 3")


class StaleAndConfirmTests(unittest.TestCase):
    def test_stale_brief_says_the_call_is_not_current(self) -> None:
        facts = _facts(decision_fresh=False)
        ctx = _context(_basis(), fresh=False)
        with mock.patch("telemetry.engineer_v2.proposals.evaluate_proposal") as evaluate, mock.patch(
            "telemetry.engineer_v2.proposals.speak_proposal"
        ) as speak:
            with tempfile.TemporaryDirectory() as tmp:
                memory = ConversationMemory("race-a", root=Path(tmp), load=False)
                turn = memory.respond("What if we box now?", facts, ctx=ctx)
        evaluate.assert_not_called()
        speak.assert_not_called()
        self.assertIn("The call isn't current.", turn.spoken)
        self.assertIn("not changed", turn.spoken.lower())
        self.assertIsNone(turn.delta_s)
        self.assertIsNone(turn.evaluation)
        self.assertNotIn("track position", turn.spoken.lower())
        self.assertFalse(_NUMBER.search(_PHASE.sub("phase five", turn.spoken)))
        self.assertEqual(facts.action, "STAY_OUT")
        self.assertEqual(memory.confirmed, [])

    def test_confirmation_is_recorded_only_after_yes(self) -> None:
        facts = _facts(target_lap=35)
        ctx = _context(_fast_basis(), target=35)
        strategy_before = json.dumps(ctx.strategy, sort_keys=True)
        with tempfile.TemporaryDirectory() as tmp:
            memory = ConversationMemory("race-a", root=Path(tmp), load=False)
            alone = memory.respond("yes", facts, ctx=ctx)
            self.assertEqual(memory.confirmed, [])
            self.assertIn("Nothing is confirmed", alone.spoken)
            self.assertIn("Phase 5", alone.spoken)
            self.assertFalse(alone.confirmed)

            offer = memory.respond("Box now.", facts, ctx=ctx)
            direct = evaluate_proposal(ctx, 19)
            self.assertTrue(offer.asked_confirmation)
            self.assertEqual(memory.confirmed, [])
            self.assertIsNotNone(memory.pending)
            self.assertEqual(memory.pending["delta_s"], direct["delta_s"])
            self.assertEqual(memory.pending["preferred"], "candidate")

            question = memory.respond("How's my fuel?", facts, ctx=ctx)
            self.assertEqual(question.route, "conversation")
            self.assertIsNone(memory.pending)
            self.assertEqual(memory.confirmed, [])
            denied = memory.respond("yes", facts, ctx=ctx)
            self.assertEqual(memory.confirmed, [])
            self.assertIn("Nothing is confirmed", denied.spoken)

            offer = memory.respond("Box now.", facts, ctx=ctx)
            self.assertTrue(offer.asked_confirmation)
            agreed = memory.respond("yes", facts, ctx=ctx)
            self.assertEqual(len(memory.confirmed), 1)
            record = memory.confirmed[0]
            self.assertEqual(record.driver_text, "Box now.")
            self.assertEqual(record.confirmation_text, "yes")
            self.assertEqual(record.delta_s, direct["delta_s"])
            self.assertEqual(record.preferred, "candidate")
            self.assertEqual(record.requested_lap, 19)
            self.assertFalse(record.adopted_by_strategy)
            self.assertTrue(agreed.confirmed)
            self.assertIsNone(agreed.delta_s)
            self.assertIn("The plan stays Phase 5's unless the strategy system adopts it.", agreed.spoken)
            _assert_no_invented_number(self, agreed.spoken, None, "yes")
            self.assertIsNone(memory.pending)

            restored = ConversationMemory("race-a", root=Path(tmp))
            self.assertEqual(len(restored.confirmed), 1)
            self.assertFalse(restored.confirmed[0].adopted_by_strategy)
            self.assertEqual(restored.confirmed[0].delta_s, direct["delta_s"])

        self.assertEqual(facts.action, "STAY_OUT")
        self.assertEqual(ctx.action, "STAY_OUT")
        self.assertEqual(json.dumps(ctx.strategy, sort_keys=True), strategy_before)

    def test_yes_after_a_slower_box_does_not_confirm(self) -> None:
        facts = _facts()
        ctx = _context(_basis())
        with tempfile.TemporaryDirectory() as tmp:
            memory = ConversationMemory("race-a", root=Path(tmp), load=False)
            turn = memory.respond("What if we box now?", facts, ctx=ctx)
            self.assertIn(_TRACK, turn.spoken)
            self.assertFalse(turn.asked_confirmation)
            self.assertIsNone(memory.pending)
            yes = memory.respond("confirm", facts, ctx=ctx)
        self.assertEqual(memory.confirmed, [])
        self.assertIn("Nothing is confirmed", yes.spoken)
        self.assertEqual(facts.action, "STAY_OUT")


class AuthorityTests(unittest.TestCase):
    def test_decide_and_simulate_are_not_called(self) -> None:
        import telemetry.decision_engine as decision_engine
        import telemetry.pit_window as pit_window
        import telemetry.strategy_sim as strategy_sim

        facts = _facts()
        ctx = _context(_basis())
        with mock.patch.object(pit_window, "decide", side_effect=AssertionError("decide")), mock.patch.object(
            strategy_sim, "simulate", side_effect=AssertionError("simulate")
        ), mock.patch.object(decision_engine, "decide", side_effect=AssertionError("decide")):
            with tempfile.TemporaryDirectory() as tmp:
                memory = ConversationMemory("race-a", root=Path(tmp), load=False)
                memory.respond("Mate, these tyres are starting to go.", facts, ctx=ctx)
                memory.respond("What if we box now?", facts, ctx=ctx)
                memory.respond("Alright, let's extend.", facts, ctx=ctx)
                memory.respond("yes", facts, ctx=ctx)
        self.assertEqual(facts.action, "STAY_OUT")

    def test_sources_do_not_call_the_pit_authority(self) -> None:
        for name in ("memory.py", "proposals.py"):
            text = (_ROOT / "telemetry" / "engineer_v2" / name).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"strategy_for\s*\(", text), name)
            self.assertIsNone(re.search(r"\.decide\s*\(", text), name)
            self.assertIsNone(re.search(r"\bsimulate\s*\(", text), name)

    def test_future_hook_is_a_caller_argument_only(self) -> None:
        self.assertIn("strategy_for", FUTURE_STRATEGY_HOOK)
        self.assertIn("confirmed_proposal", FUTURE_STRATEGY_HOOK)
        self.assertIn("Do not edit inside decide or simulate", FUTURE_STRATEGY_HOOK)
        self.assertNotIn("strategy_for(", FUTURE_STRATEGY_HOOK)


if __name__ == "__main__":
    unittest.main()
