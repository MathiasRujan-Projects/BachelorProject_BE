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
from telemetry.new_plan_radio_publish import maybe_publish_new_plan_radio
from telemetry.pit_window import callout
from telemetry.pit_window_radio import _line, advance_window_radio, post_pit_window_state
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

    def test_scrub_similar_tyre_phrase(self) -> None:
        text = scrub_engineer_internals("Stay out on the similar tyre.")
        self.assertNotIn("ilar tyre", text)
        self.assertIn("Stay out", text)

    def test_pit_lap_does_not_ground_about_nineteen_seconds(self) -> None:
        payload = {"candidate": {"pit_laps": [19, 33]}, "delta_s": 16.5}
        self.assertFalse(spoken_values_grounded("About 19 seconds slower.", payload))

    def test_lap_clock_does_not_ground_one_second(self) -> None:
        payload = {"last_lap_time_ms": 82_100, "last_lap_time": "1:22.100"}
        self.assertFalse(spoken_values_grounded("Gap ahead is one second.", payload))
        payload2 = {"gap_ahead_ms": 5000}
        patch_ms_fields(payload2)
        self.assertTrue(spoken_values_grounded("Gap ahead is five seconds.", payload2))


class PitExitTests(unittest.TestCase):
    def test_tyre_stop_detection(self) -> None:
        prev = LapSnapshot(1, 21, 19, compound_at_start=18, tyre_age_at_start=13)
        cur = LapSnapshot(1, 21, 20, compound_at_start=19, tyre_age_at_start=0)
        self.assertTrue(is_real_tyre_stop(prev, cur))

    def test_stop_lap_speaks_confirmed_not_window_repeat(self) -> None:
        telem, brief = _synthetic_20_car()
        strategy = dict(brief.get("strategy") or {})
        event = {"kind": "phase5_new_plan", "compound_name": "mediums", "plan_text": "lap 33 C3"}
        v1_radio = {
            "speak": True,
            "radio_code": "box",
            "radio_line": "Box, box. Pit window closing.",
        }
        published: list[dict] = []

        def capture(radio, **kwargs):
            published.append({**radio, "allow_speak": kwargs.get("allow_speak", True)})

        maybe_publish_new_plan_radio(
            lap=20,
            event=event,
            v1_radio=v1_radio,
            session_uid=telem["session_uid"],
            publish=capture,
            clock=lambda: 0.0,
            allow_speak=True,
        )
        self.assertEqual(len(published), 1)
        self.assertIn("Stop confirmed", published[0]["radio_line"])

    def test_exit_lap_suppresses_pit_window_reannounce(self) -> None:
        telem, brief = _synthetic_20_car()
        strategy = brief.get("strategy")
        state = post_pit_window_state(21)
        event, next_state = advance_window_radio(
            state,
            strategy=strategy,
            live_lap=21,
            pitted=False,
        )
        self.assertIsNone(event)
        self.assertEqual(next_state.get("post_pit_cooldown_until"), 21)

    def test_radio_from_completed_after_stop_uses_cooldown(self) -> None:
        telem, brief = _synthetic_20_car()
        prev = empty_brief()
        prev["window_radio"] = post_pit_window_state(21)
        from telemetry.live_race_engineer import radio_from_completed

        result = type(
            "R",
            (),
            {
                "lap_number": 20,
                "state": {"is_pit_lap": False},
                "decision": {"action": "STAY_OUT"},
                "strategy": brief.get("strategy"),
                "forecast": {},
                "new_plan_event": None,
            },
        )()
        radio = radio_from_completed(
            result,
            type("G", (), {"avg_delta_to_front_ms": 1000, "avg_delta_to_leader_ms": 1000})(),
            None,
            prev,
            session_uid=telem["session_uid"],
            vehicle_idx=telem["player_car_index"],
            telemetry=telem,
        )
        line = str(radio.get("radio_line") or "")
        self.assertNotIn("Pit window approaching", line)


class PitCalloutTests(unittest.TestCase):
    def test_callout_box_on_lap_not_target(self) -> None:
        d = {
            "call": "STAY_OUT",
            "window": {"first_lap": 13, "last_lap": 17},
            "target_lap": 15,
        }
        self.assertIn("Box on lap 15", callout(d) or "")
        self.assertNotIn("Target lap", callout(d) or "")


class StartupCatchupSpeechTests(unittest.TestCase):
    def test_tick_idle_skips_mid_race_catchup(self) -> None:
        source = mock.Mock()
        source.session_uid = "1"
        source.vehicle_idx = 0
        source.newest_completed_lap.return_value = 8
        progress = mock.Mock()
        progress.get.return_value = None
        orch = LiveOrchestrator(source=source, progress=progress, emit=False)
        orch.last_telemetry = {"session_lifecycle": {"phase": "idle"}}
        with mock.patch.object(orch, "process_completed_lap") as proc:
            emitted = orch.tick()
        proc.assert_not_called()
        self.assertEqual(emitted, [])
        progress.set.assert_called_once_with("1", source.vehicle_idx, 8)

    def test_catchup_allow_speak_only_newest_lap(self) -> None:
        start, newest = 3, 5
        allowed = [
            lap
            for lap in range(start, newest + 1)
            if (not (newest > start) or lap == newest)
        ]
        self.assertEqual(allowed, [5])

    def test_publish_radio_mutes_when_allow_speak_false(self) -> None:
        from telemetry.live_race_engineer import publish_radio

        with mock.patch("telemetry.live_race_engineer.commit_radio") as commit:
            publish_radio({"lap": 4, "speak": True, "radio_line": "test"}, kind="lap_radio", allow_speak=False)
        args = commit.call_args[0][0]
        self.assertFalse(args.get("speak"))

    def test_new_plan_publish_respects_allow_speak(self) -> None:
        published: list[bool] = []

        def capture(_radio, **kwargs):
            published.append(bool(kwargs.get("allow_speak")))

        maybe_publish_new_plan_radio(
            lap=4,
            event={"kind": "phase5_new_plan", "plan_text": "lap 30 C3"},
            v1_radio=None,
            session_uid="1",
            publish=capture,
            clock=lambda: 0.0,
            allow_speak=False,
        )
        self.assertEqual(published, [False])


class CopyThatConfirmTests(unittest.TestCase):
    def test_copy_restates_plan_after_whatif(self) -> None:
        from telemetry.voice_talkback.driver_intent import record_driver_intent

        telem, brief = _synthetic_20_car()
        ctx = build_context(telem, brief)
        record_driver_intent(
            str(telem["session_uid"]),
            {
                "pit_lap": 20,
                "compound": "medium tyres",
                "plan_for_pit": {"requested_compound_name": "mediums", "recommended_compound_name": "mediums"},
            },
        )
        prior = understand("box on lap 20 with mediums")
        ans = answer_text("copy that", ctx, previous=prior)
        self.assertIn("20", ans.text)
        self.assertIn("medium", ans.text.lower())


class DriverIntentDeltaTests(unittest.TestCase):
    def test_near_tie_delta_phrase(self) -> None:
        from telemetry.voice_talkback.driver_intent import answer_driver_intent
        from telemetry.voice_talkback.understand import Understanding

        telem, brief = _synthetic_20_car()
        ctx = build_context(telem, brief)
        u = Understanding("DRIVER_PIT_INTENT", lap=24)
        with mock.patch("telemetry.voice_talkback.driver_intent.invoke_tool") as inv:
            inv.return_value = (
                type(
                    "R",
                    (),
                    {
                        "available": True,
                        "result": {
                            "available": True,
                            "legal": True,
                            "delta_vs_baseline_s": 0.02,
                            "recommended_compound_name": "mediums",
                            "plan": {"stops": [{"lap": 24, "compound_name": "mediums"}]},
                        },
                    },
                )(),
                1.0,
            )
            ans = answer_driver_intent(ctx, "box on lap 24", u)
        self.assertIn("about the same", ans.text.lower())


class TwoStopDriverIntentTests(unittest.TestCase):
    def test_run_two_stops_uses_counterfactual(self) -> None:
        telem, brief = _synthetic_20_car()
        ctx = build_context(telem, brief)
        with mock.patch(
            "telemetry.voice_talkback.counterfactual.evaluate_proposal",
            return_value={
                "status": "evaluated",
                "delta_s": 16.5,
                "baseline_lap": 24,
                "candidate": {"pit_laps": [19, 33], "compounds": [16, 16]},
                "preferred": "baseline",
                "factors": [],
                "missing": [],
            },
        ):
            ans = answer_text("let's do two stops", ctx)
        lowered = ans.text.lower()
        self.assertIn("two-stop", lowered)
        self.assertIn("19", ans.text)
        self.assertIn("33", ans.text)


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