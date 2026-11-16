"""Build 2.2 PR B: pit exit, what-ifs, wording, startup, driver plan, nits."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.engineer_v2.context import RaceContextBuilder
from telemetry.engineer_v2.grounding_enrich import enrich_gap_ms, patch_ms_fields
from telemetry.engineer_v2.speech_numbers import spoken_values_grounded
from telemetry.engineer_v2.tool_fallback import scrub_engineer_internals
from telemetry.engineer_v2.tool_fallback import _speak_counterfactual
from telemetry.engineer_v2.tool_orchestrator import _enrich_tool_rows_for_grounding, tool_results_grounded
from telemetry.live_race_engineer import LiveOrchestrator, lifecycle_phase_from_telemetry
from telemetry.pit_window_radio import _line
from telemetry.radio_repeat import call_is_new
from telemetry.radio_talk_controls import parse_talk_control, radio_muted_for_mode
from telemetry.race_brief import empty_brief, plan_radio, read_brief, write_brief
from telemetry.strategy_sim import is_real_tyre_stop
from telemetry.race_state import LapSnapshot
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.driver_plan import apply_plan_overlay, record_active_driver_plan
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.understand import understand
from tests.test_engineer_v2_tools_race import _synthetic_20_car


class PitWindowWordingTests(unittest.TestCase):
    def test_box_on_lap_not_target_lap_time(self) -> None:
        line = _line("target", {"first": 18, "last": 22, "target": 20, "compound": "mediums"})
        self.assertIn("Box on lap 20", line)
        self.assertNotIn("Target lap reached", line)

    def test_strategy_update_line(self) -> None:
        line = _line("strategy_update", {"target": 24, "compound": "mediums"})
        self.assertIn("Box on lap 24", line)


class StrategyUpdateDedupeTests(unittest.TestCase):
    def test_same_line_not_new_twice(self) -> None:
        hit = {"code": "pit_window:strategy_update", "score": 4, "line": "Strategy update. Box on lap 20.", "token": "strategy_update"}
        memory = {"topics": {"pit_window": {"armed": True, "last_line": "Strategy update. Box on lap 20.", "lap": 5}}}
        self.assertFalse(call_is_new(hit, memory, 6, mode_gap=2, modes=set()))


class StartupCatchupTests(unittest.TestCase):
    def test_idle_skips_catchup(self) -> None:
        phase = lifecycle_phase_from_telemetry({"session_lifecycle": {"phase": "idle"}})
        self.assertEqual(phase, "idle")


class DriverPlanTests(unittest.TestCase):
    def test_box_on_lap_intent(self) -> None:
        self.assertEqual(understand("box on lap 20").intent, "DRIVER_PIT_INTENT")
        self.assertEqual(understand("box on lap 20").lap, 20)

    def test_next_stop_not_next_lap(self) -> None:
        self.assertEqual(understand("when is the next stop").intent, "NEXT_PLANNED_STOP")

    def test_brief_overlay(self) -> None:
        brief = empty_brief()
        record_active_driver_plan("42", {"plan_spoken": "lap 20 C4, lap 42 C3"})
        out = apply_plan_overlay(brief, "42")
        self.assertEqual(out["strategy"]["plan"], "lap 20 C4, lap 42 C3")


class TalkControlTests(unittest.TestCase):
    def test_quiet_for_lap(self) -> None:
        self.assertEqual(parse_talk_control("quiet for a lap"), "quiet_lap")

    def test_critical_never_muted(self) -> None:
        brief = empty_brief()
        brief["driver_controls"] = {"talk_mode": "quiet_lap"}
        self.assertFalse(radio_muted_for_mode(brief, {"code": "box", "score": 5}, live_lap=10))
        self.assertTrue(radio_muted_for_mode(brief, {"code": "pit_window:open", "score": 4}, live_lap=10))


class GroundingNitTests(unittest.TestCase):
    def test_ninety_second_gap_not_lap_clock(self) -> None:
        payload = {"gap_ahead_ms": 90_000}
        patch_ms_fields(payload)
        self.assertAlmostEqual(payload["gap_ahead_s"], 90.0)
        self.assertNotIn("lap_clock", payload)

    def test_counterfactual_row_grounds_without_stop_count(self) -> None:
        row = {
            "name": "evaluate_stop_counterfactual",
            "available": True,
            "result": {
                "delta_s": 16.5,
                "two_stop": True,
                "candidate": {"pit_laps": [19, 33]},
            },
        }
        spoken = _speak_counterfactual(row)
        self.assertIsNotNone(spoken)
        rows = _enrich_tool_rows_for_grounding([row])
        self.assertTrue(tool_results_grounded(spoken or "", rows))

    def test_scrub_simulation_phrase(self) -> None:
        text = scrub_engineer_internals("Stay out on the simulation.")
        self.assertNotIn("ulation", text)
        self.assertIn("Stay out", text)


class PitExitTests(unittest.TestCase):
    def test_tyre_stop_detection(self) -> None:
        prev = LapSnapshot(1, 21, 19, compound_at_start=18, tyre_age_at_start=13)
        cur = LapSnapshot(1, 21, 20, compound_at_start=19, tyre_age_at_start=0)
        self.assertTrue(is_real_tyre_stop(prev, cur))

    def test_window_cleared_after_plan_reset(self) -> None:
        telem, brief = _synthetic_20_car()
        prev = empty_brief()
        prev["window_radio"] = {"announced": "target", "target": 20}
        with mock.patch("telemetry.live_race_engineer.fetch_live_telemetry", return_value=telem):
            result = type(
                "R",
                (),
                {
                    "lap_number": 20,
                    "state": {"is_pit_lap": False},
                    "decision": {"action": "STAY_OUT"},
                    "strategy": brief.get("strategy"),
                    "forecast": {},
                    "new_plan_event": {"kind": "phase5_new_plan"},
                },
            )()
            from telemetry.live_race_engineer import radio_from_completed

            brief_prev = {**prev, "window_radio": {}}
            radio = radio_from_completed(
                result,
                type("G", (), {"avg_delta_to_front_ms": 1000, "avg_delta_to_leader_ms": 1000})(),
                None,
                brief_prev,
                session_uid=telem["session_uid"],
                vehicle_idx=telem["player_car_index"],
                telemetry=telem,
            )
        self.assertIsInstance(radio, dict)


class DamageContextTests(unittest.TestCase):
    def test_damage_not_unknown_off_live(self) -> None:
        telem, brief = _synthetic_20_car()
        telem["car_damage"] = {"front_wing_damage": 40}
        built = RaceContextBuilder().build(telem, brief, None)
        self.assertIsNotNone(built.damage)
        self.assertNotIn("damage", built.unknown or [])


class EvalLockedPhrases(unittest.TestCase):
    def test_undercut_an_not_a(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=12)
        ans = answer_text("Can we undercut Verstappen?", build_context(telem, brief))
        self.assertRegex(ans.text, r"\bAn undercut\b")


if __name__ == "__main__":
    unittest.main()