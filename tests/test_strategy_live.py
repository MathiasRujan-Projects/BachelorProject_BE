"""PHASE 5 wiring: Decision Engine BOX from the simulator, live orchestrator, brief, radio."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.decision_engine import GapContext, Predictions, decide  # noqa: E402
from telemetry.live_race_engineer import (  # noqa: E402
    LiveOrchestrator,
    MemoryLapSource,
    MemoryProgress,
    radio_from_completed,
)
from telemetry.ml_models import extract_features  # noqa: E402
from telemetry.race_brief import empty_brief  # noqa: E402
from telemetry.race_state import build_race_state  # noqa: E402
from telemetry.radio_voice import local_reply  # noqa: E402
from telemetry.strategy_model import fit_prior  # noqa: E402
from telemetry.strategy_sim import assumed_damage_cost  # noqa: E402
from tests.test_strategy_model import _race  # noqa: E402

TOTAL = 40


def _strategy(box: bool, gain_s: float) -> dict:
    return {
        "available": True,
        "lap": 20,
        "total_laps": TOTAL,
        "box_this_lap": box,
        "plan": "lap 21 C4" if box else "lap 30 C4",
        "stops": [],
        "repair_front_wing": False,
        "alternative": "lap 30 C4",
        "alternative_loss_s": 1.2,
        "box_now_vs_stay_s": -gain_s,
        "if_box_now": "lap 21 C4",
        "front_wing_pct": 0.0,
    }


def _decide(strategy):
    race = _race(9, "Z")
    current = race[19]
    seen = race[:20]
    return decide(
        state=build_race_state(current, seen),
        current=current,
        features=extract_features(current, seen),
        predictions=Predictions(),
        gaps=GapContext(),
        strategy=strategy,
    )


class DecisionEngineTests(unittest.TestCase):
    def test_box_when_simulator_says_box_now(self) -> None:
        d = _decide(_strategy(True, 3.5))
        self.assertEqual(d["action"], "BOX")
        self.assertEqual(d["box_source"], "phase5_strategy_sim")
        self.assertIn("strategy", d["reason"])
        self.assertAlmostEqual(d["scores"]["BOX"]["total"], 3.5)

    def test_no_box_when_staying_out_is_faster(self) -> None:
        d = _decide(_strategy(False, -2.0))
        self.assertNotEqual(d["action"], "BOX")

    def test_held_box_call_does_not_box(self) -> None:
        d = _decide(_strategy(False, 1.0))
        self.assertNotEqual(d["action"], "BOX")
        self.assertEqual(d["scores"]["BOX"]["box_now_gain_s"], 1.0)

    def test_without_strategy_phase4_path_is_unchanged(self) -> None:
        d = _decide(None)
        self.assertEqual(d["box_source"], "phase4_degraded_no_optional")
        self.assertIsNone(d["strategy"])
        self.assertNotIn("box_now_gain_s", d["scores"].get("BOX", {}))
        self.assertTrue(d["degraded_mode"]["optional_box_suppressed"])

    def test_unavailable_strategy_falls_back(self) -> None:
        d = _decide({"available": False, "reason": "total laps unknown"})
        self.assertEqual(d["box_source"], "phase4_degraded_no_optional")


class OrchestratorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))
        self.race = _race(9, "Z", slope_ms=60.0)

    def _orch(self, **source_kwargs) -> tuple[LiveOrchestrator, MemoryLapSource]:
        src = MemoryLapSource(self.race, session_uid=9, vehicle_idx=21, **source_kwargs)
        orch = LiveOrchestrator(
            source=src,
            progress=MemoryProgress(),
            emit=False,
            strategy_prior=self.prior,
            damage_cost=assumed_damage_cost(),
        )
        orch.progress.set(9, 21, 14)
        src.complete(15)
        return orch, src

    def test_completed_lap_carries_strategy_and_forecast(self) -> None:
        orch, _src = self._orch(total_laps=TOTAL)
        out = orch.tick()
        self.assertEqual(len(out), 1)
        r = out[0]
        self.assertTrue(r.strategy["available"])
        self.assertTrue(r.forecast["available"])
        self.assertEqual(r.decision["box_source"], "phase5_strategy_sim")
        self.assertIn("STRATEGY", r.message)
        self.assertIn("Plan:", r.message)
        self.assertIsNotNone(r.forecast["tyre_laps_to_cliff"])
        brief = radio_from_completed(r, GapContext(), None, empty_brief(), session_uid=9, vehicle_idx=21)
        self.assertEqual(brief["strategy"]["plan"], r.strategy["plan"])
        self.assertIn("10", brief["forecast"]["horizons"])
        json.dumps(brief)

    def test_unknown_total_laps_keeps_forecast_and_phase4_box(self) -> None:
        orch, _src = self._orch(total_laps=None)
        r = orch.tick()[0]
        self.assertFalse(r.strategy["available"])
        self.assertTrue(r.forecast["available"])
        self.assertEqual(r.decision["box_source"], "phase4_degraded_no_optional")

    def test_wing_damage_from_source_reaches_the_plan(self) -> None:
        wing = {lap: (60.0 if lap == 15 else 0.0) for lap in range(1, TOTAL + 1)}
        orch, _src = self._orch(total_laps=TOTAL, wing=wing)
        r = orch.tick()[0]
        self.assertEqual(r.strategy["front_wing_pct"], 60.0)
        self.assertTrue(r.strategy["box_this_lap"])
        self.assertTrue(r.strategy["repair_front_wing"])
        self.assertEqual(r.decision["action"], "BOX")

    def test_future_laps_do_not_reach_the_strategy(self) -> None:
        orch_a, _ = self._orch(total_laps=TOTAL)
        self.race = self.race[:15] + _race(9, "Z", slope_ms=999.0)[15:]
        orch_b, _ = self._orch(total_laps=TOTAL)
        self.assertEqual(orch_a.tick()[0].strategy, orch_b.tick()[0].strategy)

    def test_measured_pit_loss_reaches_simulator_and_message(self) -> None:
        orch, _src = self._orch(total_laps=TOTAL)
        orch.pit_loss = {"pit_loss_ms": 23400.0, "source": "pit_loss_v1", "reliability": "medium", "n_stops": 2}
        r = orch.tick()[0]
        self.assertEqual(r.strategy["pit_loss"]["pit_loss_ms"], 23400.0)
        self.assertIn("Pit loss:              23.4 s   (measured, 2 stops, medium)", r.message)

    def test_without_pit_loss_the_fixed_default_is_shown(self) -> None:
        orch, _src = self._orch(total_laps=TOTAL)
        r = orch.tick()[0]
        self.assertEqual(r.strategy["pit_loss"]["source"], "fixed_default")
        self.assertIn("18.0 s   (fixed assumption)", r.message)

    def test_no_prior_means_no_strategy_block(self) -> None:
        orch, _src = self._orch(total_laps=TOTAL)
        orch.strategy_prior = None
        r = orch.tick()[0]
        self.assertIsNone(r.strategy)
        self.assertNotIn("STRATEGY", r.message)


class RadioTests(unittest.TestCase):
    BRIEF = {
        "action": "STAY_OUT",
        "tyres": {"tyre_age_at_start": 12, "wear_delta_avg": 1.4},
        "fuel": {"fuel_consumed_kg": 1.5},
        "strategy": _strategy(False, -2.0),
        "forecast": {"available": True, "tyre_laps_to_cliff": 9, "fuel_margin_laps": -0.4},
    }

    def test_plan_question_gets_the_plan(self) -> None:
        text = local_reply("what's the plan?", self.BRIEF)
        self.assertIn("STAY OUT", text)
        self.assertIn("lap 30 C4", text)

    def test_tyre_question_gets_remaining_life(self) -> None:
        self.assertIn("about 9 more laps", local_reply("how are the tyres?", self.BRIEF))

    def test_fuel_question_gets_the_margin(self) -> None:
        self.assertIn("short by 0.4 laps", local_reply("fuel ok?", self.BRIEF))

    def test_broken_wing_gets_the_plan_after_the_stop(self) -> None:
        brief = {**self.BRIEF, "repairs": ["Front wing 42%"]}
        text = local_reply("wing is broken", brief)
        self.assertTrue(text.startswith("Box this lap."))
        self.assertIn("Plan if we box now: lap 21 C4.", text)

    def test_without_strategy_replies_are_unchanged(self) -> None:
        text = local_reply("should we box?", {"action": "STAY_OUT", "decision_reason": "pace is fine"})
        self.assertEqual(text, "The call is STAY OUT. pace is fine.")


if __name__ == "__main__":
    unittest.main()
