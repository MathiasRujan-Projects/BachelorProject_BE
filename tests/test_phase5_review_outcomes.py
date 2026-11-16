"""PR review outcome tests: spoken lines, plans, tool schema."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_RADIO_PLANNER", "rules")

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.engineer_v2.tools_registry import ToolSession, plan_for_pit_tool  # noqa: E402
from telemetry.phase5_damage import (  # noqa: E402
    damage_information_line,
    maybe_set_damage_ack_from_driver_text,
    reset_damage_session_store,
)
from telemetry.pit_window import callout, decide  # noqa: E402
from telemetry.radio_importance import score_importance  # noqa: E402
from telemetry.race_brief import plan_radio  # noqa: E402
from telemetry.engineer_v2.p6_tick import (  # noqa: E402
    FORECAST_TYRE_CLIFF_SHADOW_MAX_LAPS,
    detect_forecast_tyre_cliff,
)
from telemetry.engineer_v2.contract import RaceFacts  # noqa: E402
from telemetry.engineer_v2.model_facts import Fact, ModelFacts  # noqa: E402
from telemetry.strategy_model import LiveState, fit_prior  # noqa: E402
from telemetry.strategy_sim import (  # noqa: E402
    plan_wear_cap_pct,
    new_stint_model,
    simulate,
)
from tests.test_phase5_build21 import _monza_27_scenario  # noqa: E402
from tests.test_strategy_model import _race  # noqa: E402


class DamageRadioOutcomeTests(unittest.TestCase):
    def test_stay_out_wing_51_information_not_box(self) -> None:
        line = damage_information_line(
            ["Front wing 51%"],
            {
                "call": "STAY_OUT",
                "cost_basis": {"damage_unrepaired_ms": 3200},
            },
        )
        self.assertIsNotNone(line)
        assert line is not None
        self.assertIn("51%", line)
        self.assertIn("stay out", line.lower())
        self.assertIn("3.2 s per lap", line)
        scored = score_importance(
            action="STAY_OUT",
            repair_reasons=[],
            damage_info_line=line,
        )
        lines = [h["line"] for h in scored["reasons"] if h.get("code") == "damage:info"]
        self.assertEqual(len(lines), 1)
        self.assertNotIn("Box this lap", lines[0])
        brief = plan_radio(
            {},
            lap=0,
            live_lap=1,
            action="STAY_OUT",
            repair_reasons=["Front wing 51%"],
            strategy={"call": "STAY_OUT", "available": True, "cost_basis": {"damage_unrepaired_ms": 3200}},
        )
        self.assertTrue(brief["speak"])
        self.assertNotIn("Box this lap", brief["radio_line"])
        self.assertIn("stay out", brief["radio_line"].lower())


class DamageAckPhraseTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_damage_session_store()

    def test_tyres_feel_fine_does_not_ack(self) -> None:
        snap = {"session_uid": 1, "player_car_index": 21, "car_damage": {"front_wing_damage": 40}}
        self.assertFalse(maybe_set_damage_ack_from_driver_text("tyres feel fine", snap))

    def test_keep_going_alone_does_not_ack(self) -> None:
        snap = {"session_uid": 1, "player_car_index": 21, "car_damage": {"front_wing_damage": 40}}
        self.assertFalse(maybe_set_damage_ack_from_driver_text("keep going", snap))


class SofterWearFloorTests(unittest.TestCase):
    def test_c5_wear_rate_not_below_observed_c3(self) -> None:
        prior = fit_prior([])
        # Inverted prior: ridge says softer tyres wear slower (wrong for planner).
        def _wear_rate(soft, temp, age):  # noqa: ARG001
            return {5.0: 2.0, 3.0: 4.8}.get(soft, 3.0)

        prior.wear_rate_pct = _wear_rate  # type: ignore[method-assign]
        state = LiveState(
            session_uid=1,
            lap_number=10,
            softness=3.0,
            track_temperature=35.0,
            tyre_age_at_start=10.0,
            anchor_ms=79_000.0,
            anchor_age=10.0,
            anchor_fuel_mid_kg=50.0,
            slope_ms_per_lap=80.0,
            slope_prior_ms=80.0,
            slope_observed_ms=None,
            n_slope_laps=5,
            wear_end_pct=48.0,
            wear_rate_pct=4.8,
            wear_prior_pct=4.0,
            n_wear_laps=5,
            fuel_end_kg=40.0,
            fuel_rate_kg=1.2,
        )
        m16 = new_stint_model(state, prior, 16)
        self.assertGreaterEqual(m16.wear_rate_pct, 4.8)


class MonzaC5CliffPlanTests(unittest.TestCase):
    def test_laps_1_20_no_c5_stint_over_cliff_margin(self) -> None:
        race = _monza_27_scenario()
        prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))
        cap = plan_wear_cap_pct()
        for i in range(min(20, len(race))):
            sim = simulate(
                race[i],
                race[: i + 1],
                prior,
                total_laps=27,
                session_type=15,
                track_id=11,
                weather=0,
            )
            if not sim.get("available"):
                continue
            best = sim.get("best") or {}
            flags = list(best.get("flags") or [])
            if "cliff_exceeded" in flags:
                continue
            wears = best.get("stint_wear_end_pct") or []
            for j, stop in enumerate(best.get("stops") or []):
                if int(stop.get("compound") or 0) != 16:
                    continue
                idx = j + 1
                if idx < len(wears) and wears[idx] is not None:
                    end = float(wears[idx])
                    if "wear_above_cap" in flags:
                        self.assertLessEqual(
                            end,
                            cap + 8.0,
                            msg=f"lap {race[i].lap_number} C5 stint end wear {end}",
                        )
                    else:
                        self.assertLessEqual(
                            end,
                            cap,
                            msg=f"lap {race[i].lap_number} C5 stint end wear {end}",
                        )


class PitWindowCalloutTests(unittest.TestCase):
    def test_box_now_cheaper_line(self) -> None:
        curve = {18: 100.0, 19: 105.0, 20: 110.0}
        d = decide(curve, 17, 30, None, box_now_vs_stay_ms=-2500.0)
        self.assertEqual(d["reason"], "box_now_cheaper")
        self.assertEqual(callout(d), "Box this lap. Stopping now is cheaper by 2.5 s.")


class PlanForPitToolTests(unittest.TestCase):
    def _live_brief(self) -> dict:
        race = _monza_27_scenario()
        prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))
        sim = simulate(race[9], race[:10], prior, total_laps=27, session_type=15, track_id=11, weather=0)
        return {
            "lap": 10,
            "strategy": dict(sim),
            "forecast": {"available": True, "state": sim.get("state") or {}},
        }

    def test_plan_for_pit_without_prior_file(self) -> None:
        session = ToolSession(snapshot={}, brief=self._live_brief(), shadow=None)
        with (
            mock.patch("telemetry.strategy_prior_live.load_prior", return_value=None),
            mock.patch("telemetry.strategy_prior_live._manifest_for_session", return_value=None),
        ):
            report = plan_for_pit_tool(session, {"pit_lap": 18, "compound": "C4"})
        self.assertEqual(report.name, "plan_for_pit")
        self.assertTrue(report.available)

    def test_illegal_c5_names_explanation(self) -> None:
        session = ToolSession(snapshot={}, brief=self._live_brief(), shadow=None)
        with (
            mock.patch("telemetry.strategy_prior_live.load_prior", return_value=None),
            mock.patch("telemetry.strategy_prior_live._manifest_for_session", return_value=None),
        ):
            report = plan_for_pit_tool(session, {"pit_lap": 17, "compound": "C5"})
        result = report.result or {}
        if not result.get("available"):
            self.assertIn("explanation", result)


class P6CliffShadowBoundaryTests(unittest.TestCase):
    def test_shadow_band_includes_eight_lap_cliff(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        model = ModelFacts(tyre_laps_to_cliff=Fact(FORECAST_TYRE_CLIFF_SHADOW_MAX_LAPS, "phase5_forecast", True, "laps"))
        cand, reason = detect_forecast_tyre_cliff(facts, model)
        self.assertIsNone(reason)
        assert cand is not None
        self.assertEqual(cand.disposition, "shadow")

    def test_nine_laps_outside_shadow_band(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        model = ModelFacts(tyre_laps_to_cliff=Fact(FORECAST_TYRE_CLIFF_SHADOW_MAX_LAPS + 1, "phase5_forecast", True, "laps"))
        cand, reason = detect_forecast_tyre_cliff(facts, model)
        self.assertIsNone(cand)
        self.assertIsNotNone(reason)


if __name__ == "__main__":
    unittest.main()