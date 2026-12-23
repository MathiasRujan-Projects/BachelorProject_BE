"""Conversational pit questions. No database and no operational decision."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from telemetry.voice_talkback.context import RaceContext
from telemetry.voice_talkback.counterfactual import evaluate_proposal, speak_plan
from telemetry.voice_talkback.lease import active_lease, note_playback, wait_for_speakers
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.understand import Understanding, understand


def _ctx(**strategy) -> RaceContext:
    base = {
        "available": True,
        "plan": "lap 35 C3",
        "pit_window": {"first_lap": 30, "last_lap": 40},
        "recommended_tyre": "mediums",
    }
    base.update(strategy)
    return RaceContext(
        session_uid="42",
        live_lap=18,
        total_laps=71,
        decision_fresh=True,
        action="STAY_OUT",
        strategy=base,
        tyre_life=8,
        tyre_life_source="phase5_forecast",
    )


class UnderstandingTests(unittest.TestCase):
    def test_pit_question_variants_extract_the_lap(self) -> None:
        for phrase in ("Can I pit on lap 21?", "Would boxing on lap 21 be faster?", "What happens if we stop on lap 21?"):
            parsed = understand(phrase)
            self.assertEqual(parsed.intent, "PIT_PROPOSAL", phrase)
            self.assertEqual(parsed.lap, 21)

    def test_follow_up_uses_the_previous_comparison(self) -> None:
        previous = Understanding("PIT_PROPOSAL", lap=21)
        parsed = understand("What about lap 23?", previous)
        self.assertTrue(parsed.follow_up)
        self.assertEqual(parsed.lap, 23)
        ignored = understand("What about lap 23?", None)
        self.assertNotEqual(ignored.intent, "PIT_PROPOSAL")

    def test_gap_and_position_phrases(self) -> None:
        self.assertEqual(understand("What is the gap with the car in front?").intent, "GAP_AHEAD")
        self.assertEqual(understand("How much time am I losing to the car ahead?").intent, "GAP_AHEAD")
        self.assertEqual(understand("Position.").intent, "CURRENT_POSITION")
        self.assertEqual(understand("Do you copy?").intent, "RADIO_CHECK")
        self.assertEqual(understand("What is the lap time of the car ahead?").intent, "LAP_TIME_AHEAD")

    def test_gearbox_is_not_a_pit_request(self) -> None:
        self.assertEqual(understand("how is the gearbox").intent, "UNKNOWN_INTENT")

    def test_llm_only_fills_an_unknown_intent(self) -> None:
        def fake(_text: str) -> Understanding:
            return Understanding("GAP_BEHIND", source="llm")

        parsed = understand("the bloke at the back", llm=fake)
        self.assertEqual(parsed.intent, "GAP_BEHIND")
        self.assertEqual(parsed.source, "llm")
        kept = understand("Can I pit on lap 21?", llm=fake)
        self.assertEqual(kept.intent, "PIT_PROPOSAL")
        self.assertEqual(kept.source, "rules")


class CounterfactualTests(unittest.TestCase):
    def test_requested_lap_is_compared_without_inventing_time(self) -> None:
        spoken = answer_text("Can I pit on lap 21?", _ctx())
        self.assertEqual(spoken.intent, "PIT_PROPOSAL")
        self.assertIn("can't put a race time", spoken.text)
        self.assertIsNone(spoken.details["counterfactual"]["delta_s"])
        self.assertIn("unchanged", spoken.text.lower())

    def test_follow_up_evaluates_the_new_lap(self) -> None:
        ctx = _ctx()
        first = answer_text("Can I pit on lap 21?", ctx)
        previous = Understanding("PIT_PROPOSAL", lap=21)
        second = answer_text("What about lap 32?", ctx, previous=previous)
        self.assertEqual(second.details["understanding"]["lap"], 32)
        self.assertIn("can't put a race time", second.text)

    def test_missing_baseline_is_named(self) -> None:
        ctx = _ctx(plan="", pit_window={}, target_lap=None)
        ctx.strategy = {"available": True}
        spoken = answer_text("Can I pit on lap 21?", ctx)
        self.assertIn("baseline stop lap", spoken.text)

    def test_stale_call_and_past_lap(self) -> None:
        ctx = _ctx()
        ctx.live_lap = 30
        spoken = answer_text("Can I pit on lap 21?", ctx)
        self.assertIn("already behind", spoken.text)
        ctx.decision_fresh = False
        strategy = answer_text("What strategy are we on?", ctx)
        self.assertNotIn("the call isn't current", strategy.text.lower())
        should = answer_text("Should I box?", ctx)
        self.assertIn("not current", should.text)

    def test_plan_does_not_speak_a_c_code_without_a_visual_name(self) -> None:
        named = speak_plan("lap 35 C3", {"recommended_tyre": "mediums"})
        self.assertIn("medium tyres", named)
        self.assertNotIn("C3", named)
        unnamed = speak_plan("lap 35 C3", {})
        self.assertNotIn("C3", unnamed)
        self.assertIn("no soft, medium, or hard name", unnamed)

    def test_safety_car_is_advisory_only(self) -> None:
        ctx = _ctx()
        ctx.safety_car = "sc"
        facts = evaluate_proposal(ctx, 32)
        self.assertEqual(facts["status"], "insufficient_data")
        self.assertIsNone(facts["delta_s"])


class CostedComparisonTests(unittest.TestCase):
    def _basis(self) -> dict:
        return {
            "lap": 18,
            "total_laps": 71,
            "anchor_ms": 90000.0,
            "anchor_age": 8.0,
            "tyre_age_at_start": 10.0,
            "slope_ms_per_lap": 80.0,
            "wear_end_pct": 25.0,
            "wear_rate_pct": 1.5,
            "current_compound": 17,
            "pit_loss_ms": 20000.0,
            "pit_loss_source": "circuit",
            "min_stint_laps": 3,
            "compound_rule": "compound_change_not_required",
            "model_version": "phase5_v2",
            "models": {"17": {"fresh_ms": 88000.0, "slope_ms": 40.0, "wear_rate_pct": 1.2}},
            "tyre_labels": {"17": "mediums"},
            "damage_unrepaired_ms": 0.0,
            "damage_repaired_ms": 0.0,
            "repair_ms": 0.0,
        }

    def _race(self, **extra) -> RaceContext:
        strategy = {
            "available": True,
            "plan": "lap 35 mediums",
            "target_lap": 35,
            "pit_window": {"first_lap": 30, "last_lap": 40},
            "recommended_tyre": "mediums",
            "total_laps": 71,
            "cost_basis": self._basis(),
        }
        strategy.update(extra)
        return RaceContext(session_uid="42", live_lap=19, completed_lap=18, total_laps=71, decision_fresh=True, action="STAY_OUT", strategy=strategy)

    def test_delta_matches_the_stint_model_and_sign(self) -> None:
        from telemetry.strategy_sim import cost_explicit_stops

        basis = self._basis()
        base = cost_explicit_stops(basis, [(35, 17)])
        early = cost_explicit_stops(basis, [(21, 17)])
        self.assertIsNotNone(base)
        self.assertIsNotNone(early)
        expected = round((early["total_ms"] - base["total_ms"]) / 1000.0, 3)
        before = dict(self._race().strategy)
        spoken = answer_text("Can I pit on lap 21?", self._race())
        self.assertEqual(self._race().strategy["target_lap"], before["target_lap"])
        facts = spoken.details["counterfactual"]
        self.assertEqual(facts["status"], "evaluated")
        self.assertEqual(facts["delta_s"], expected)
        self.assertLess(facts["delta_s"], 0)
        self.assertEqual(facts["preferred"], "candidate")
        self.assertNotIn("C3", spoken.text)
        self.assertIn("current plan is still lap 35", spoken.text)

    def test_later_stop_and_near_tie_threshold(self) -> None:
        later = answer_text("What if we stop on lap 48?", self._race())
        self.assertEqual(later.details["counterfactual"]["requested_lap"], 48)
        self.assertGreater(later.details["counterfactual"]["delta_s"], 0)
        same = answer_text("Can I pit on lap 35?", self._race())
        self.assertEqual(same.details["counterfactual"]["preferred"], "tie")
        self.assertIn("near-tie", same.text)

    def test_pit_now_uses_the_next_entry(self) -> None:
        spoken = answer_text("Can we pit now?", self._race())
        self.assertEqual(spoken.details["counterfactual"]["requested_lap"], 19)

    def test_past_lap_finish_and_wet_are_not_numbered(self) -> None:
        ctx = self._race()
        ctx.live_lap = 30
        self.assertIn("already behind", answer_text("Can I pit on lap 21?", ctx).text)
        ctx = self._race()
        self.assertIsNone(answer_text("Can I pit on lap 71?", ctx).details["counterfactual"]["delta_s"])
        wet = self._race()
        wet.weather_code = 4
        wet_answer = answer_text("Can I pit on lap 32?", wet)
        self.assertEqual(wet_answer.details["counterfactual"]["status"], "unsupported")
        self.assertIsNone(wet_answer.details["counterfactual"]["delta_s"])

    def test_safety_car_is_conditional(self) -> None:
        ctx = self._race()
        ctx.safety_car = "sc"
        facts = answer_text("Can I pit on lap 32?", ctx).details["counterfactual"]
        self.assertEqual(facts["status"], "conditional")
        self.assertIsNotNone(facts["delta_s"])
        self.assertIsNone(facts["preferred"])

    def test_follow_up_recomputes(self) -> None:
        ctx = self._race()
        first = answer_text("Can I pit on lap 21?", ctx)
        second = answer_text("What about lap 32?", ctx, previous=Understanding("PIT_PROPOSAL", lap=21))
        self.assertNotEqual(first.details["counterfactual"]["delta_s"], second.details["counterfactual"]["delta_s"])
        self.assertEqual(second.details["counterfactual"]["requested_lap"], 32)

    def test_mexico_distance_changes_the_horizon(self) -> None:
        from telemetry.strategy_sim import cost_explicit_stops

        full = self._basis()
        half = dict(full, total_laps=36)
        short = dict(full, total_laps=18)
        self.assertIsNotNone(cost_explicit_stops(full, [(35, 17)]))
        self.assertIsNone(cost_explicit_stops(half, [(35, 17)]))
        self.assertIsNone(cost_explicit_stops(short, [(35, 17)]))
        full_stop = cost_explicit_stops(full, [(30, 17)])
        half_stop = cost_explicit_stops(half, [(30, 17)])
        self.assertEqual(full_stop["current_stint_ms"], half_stop["current_stint_ms"])
        self.assertNotEqual(full_stop["new_stint_ms"], half_stop["new_stint_ms"])

    def test_live_distance_must_match_the_published_plan(self) -> None:
        ctx = self._race()
        ctx.total_laps = 18
        facts = answer_text("Can I pit on lap 32?", ctx).details["counterfactual"]
        self.assertEqual(facts["status"], "unsupported")
        self.assertIsNone(facts["delta_s"])
        self.assertTrue(any("race distance" in item for item in facts["missing"]))

    def test_lease_blocks_then_clears(self) -> None:
        import telemetry.voice_talkback.lease as lease

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "playback_lease.json"
            original = lease.lease_path
            lease.lease_path = lambda: path
            try:
                lease.note_playback(b"RIFF" + b"\x00" * 200, [{"message": "PIT_002"}])
                self.assertIsNotNone(lease.active_lease())
                self.assertGreaterEqual(int(lease.active_lease()["priority"]), 40)
                path.write_text('{"until": 1, "priority": 40, "seconds": 0.1}', encoding="utf-8")
                self.assertIsNone(lease.active_lease())
                self.assertEqual(lease.wait_for_speakers(0.2), "clear")
            finally:
                lease.lease_path = original


if __name__ == "__main__":
    unittest.main()
