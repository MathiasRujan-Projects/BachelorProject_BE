"""Build 2.2 PR B: pit exit, what-ifs, wording, startup, driver plan, nits."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

from scripts.eval_driver_questions import build_eval_fixture
from telemetry.engineer_v2.grounding_enrich import patch_ms_fields
from telemetry.engineer_v2.speech_numbers import spoken_values_grounded
from telemetry.radio_talk_controls import clear_talk_control_stamps, sync_talk_controls_for_session
from telemetry.race_brief import rewind_brief, write_brief, read_brief
from telemetry.engineer_v2.tool_fallback import scrub_engineer_internals
from telemetry.engineer_v2.tool_fallback import _speak_counterfactual
from telemetry.engineer_v2.tool_orchestrator import _enrich_tool_rows_for_grounding, tool_results_grounded
from telemetry.live_race_engineer import LiveOrchestrator, lifecycle_phase_from_telemetry, publish_radio
from telemetry.new_plan_radio_publish import maybe_publish_new_plan_radio
from telemetry.pit_window import callout
from telemetry.pit_window_radio import _line
from telemetry.radio_repeat import call_is_new
from telemetry.radio_talk_controls import (
    MODE_NORMAL,
    MODE_QUIET_LAP,
    apply_mode,
    effective_mode,
    parse_talk_control,
    radio_muted_for_mode,
)
from telemetry.voice_talkback.counterfactual import evaluate_two_stop
from telemetry.engineer_v2.grounding_enrich import enrich_tool_row_for_grounding
from telemetry.race_brief import empty_brief, plan_radio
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


class TalkControlStampTests(unittest.TestCase):
    def test_session_change_clears_stamps(self) -> None:
        brief = empty_brief()
        brief["session_uid"] = "1"
        brief["driver_controls"] = {
            "talk_mode": "quiet_lap",
            "talk_mode_quiet_live_lap": 21,
            "talk_mode_until_lap": 22,
        }
        out = sync_talk_controls_for_session(brief, session_uid="2")
        self.assertEqual(out["session_uid"], "2")
        self.assertEqual(out["driver_controls"].get("talk_mode"), "normal")
        self.assertNotIn("talk_mode_until_lap", out["driver_controls"])

    def test_null_stored_session_uid_is_not_same_session(self) -> None:
        brief = empty_brief()
        brief["session_uid"] = None
        brief["driver_controls"] = {
            "talk_mode": "quiet_lap",
            "talk_mode_quiet_live_lap": 5,
            "talk_mode_until_lap": 6,
        }
        out = sync_talk_controls_for_session(brief, session_uid=42)
        self.assertEqual(out["session_uid"], "42")
        self.assertEqual(out["driver_controls"].get("talk_mode"), "normal")

    def test_session_uid_compared_as_strings(self) -> None:
        brief = empty_brief()
        brief["session_uid"] = 99
        brief["driver_controls"] = {"talk_mode": "normal"}
        out = sync_talk_controls_for_session(brief, session_uid="99")
        self.assertEqual(out["driver_controls"].get("talk_mode"), "normal")
        self.assertEqual(out["session_uid"], 99)

    def test_flashback_clears_stamps(self) -> None:
        import tempfile
        from pathlib import Path

        path = Path(tempfile.mkdtemp()) / "race_brief.json"
        write_brief(
            {
                **empty_brief(),
                "session_uid": "9",
                "lap": 20,
                "driver_controls": {
                    "talk_mode": "quiet_lap",
                    "talk_mode_quiet_live_lap": 21,
                    "talk_mode_until_lap": 22,
                },
            },
            path,
        )
        rewind_brief(15, path)
        controls = read_brief(path)["driver_controls"]
        self.assertEqual(controls.get("talk_mode"), "normal")
        self.assertNotIn("talk_mode_quiet_live_lap", controls)


class TalkControlTests(unittest.TestCase):
    def test_quiet_for_lap(self) -> None:
        self.assertEqual(parse_talk_control("quiet for a lap"), "quiet_lap")

    def test_critical_never_muted(self) -> None:
        brief = empty_brief()
        brief["driver_controls"] = {"talk_mode": "quiet_lap", "talk_mode_until_lap": 12}
        self.assertFalse(radio_muted_for_mode(brief, {"code": "box", "score": 5}, live_lap=11))
        self.assertTrue(radio_muted_for_mode(brief, {"code": "pit_window:open", "score": 4}, live_lap=11))

    def test_quiet_on_live_20_mutes_completed_lap_21_only(self) -> None:
        brief = apply_mode(empty_brief(), MODE_QUIET_LAP, live_lap=20)
        self.assertEqual(brief["driver_controls"]["talk_mode_quiet_live_lap"], 21)
        self.assertEqual(brief["driver_controls"]["talk_mode_until_lap"], 22)
        brief["driver_controls"] = dict(brief["driver_controls"])
        for live, muted in ((20, False), (21, True), (22, False)):
            brief = {**brief, "driver_controls": dict(brief["driver_controls"])}
            mode = effective_mode(brief, live_lap=live)
            if live == 22:
                self.assertEqual(mode, MODE_NORMAL)
            self.assertEqual(
                radio_muted_for_mode(brief, {"code": "push", "score": 4}, live_lap=live),
                muted,
            )
        self.assertFalse(radio_muted_for_mode(brief, {"code": "box", "score": 5}, live_lap=21))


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
                "spoken_phrases": ["Two-stop"],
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

    def test_similar_tyre_scrub_leaves_intact(self) -> None:
        text = scrub_engineer_internals("The similar tyre is fine.")
        self.assertEqual(text, "The similar tyre is fine.")

    def test_pit_lap_does_not_ground_about_nineteen_seconds(self) -> None:
        payload = {"candidate": {"pit_laps": [19, 33]}, "delta_s": 16.5, "two_stop": True}
        self.assertFalse(spoken_values_grounded("About 19 seconds slower.", payload))

    def test_pit_lap_does_not_ground_nineteen_seconds_slower_without_about(self) -> None:
        payload = {"candidate": {"pit_laps": [19, 33]}, "delta_s": 16.5}
        self.assertFalse(spoken_values_grounded("19 seconds slower than the current plan.", payload))

    def test_pit_lap_does_not_ground_gap_is_nineteen_seconds(self) -> None:
        payload = {"candidate": {"pit_laps": [19, 33]}, "delta_s": 16.5}
        self.assertFalse(spoken_values_grounded("The gap is 19 seconds.", payload))

    def test_two_stop_payload_rejects_about_two_seconds_slower(self) -> None:
        payload = {
            "two_stop": True,
            "spoken_phrases": ["Two-stop"],
            "delta_s": 9.6,
            "candidate": {"pit_laps": [11, 19]},
        }
        self.assertFalse(spoken_values_grounded("About 2 seconds slower.", payload))
        self.assertFalse(spoken_values_grounded("about two seconds slower", payload))
        self.assertTrue(
            spoken_values_grounded(
                "Two-stop, laps 11 and 19, about 9.6 seconds slower.",
                payload,
            )
        )

    def test_two_stop_enriched_tool_result_grounding(self) -> None:
        telem, brief = build_eval_fixture()
        ctx = build_context(telem, brief)
        evaluation = evaluate_two_stop(ctx)
        self.assertEqual(evaluation.get("status"), "evaluated")
        self.assertEqual(evaluation["candidate"]["pit_laps"], [11, 19])
        self.assertAlmostEqual(float(evaluation["delta_s"]), 9.605, places=2)
        row = enrich_tool_row_for_grounding(
            {"name": "evaluate_stop_counterfactual", "available": True, "result": evaluation}
        )
        allowed = row["result"]
        self.assertEqual(allowed["model_versions"]["stint"], "phase5_v2")
        self.assertFalse(spoken_values_grounded("About 2 seconds slower.", allowed))
        self.assertTrue(spoken_values_grounded("About 9.6 seconds slower.", allowed))
        self.assertTrue(spoken_values_grounded("About 10 seconds slower.", allowed))
        self.assertTrue(spoken_values_grounded("Laps 11 and 19.", allowed))


class TwoStopLapUnderstandTests(unittest.TestCase):
    def test_box_on_lap_for_two_stop_keeps_lap(self) -> None:
        u = understand("box on lap 18 for a two-stop")
        self.assertEqual(u.intent, "DRIVER_PIT_INTENT")
        self.assertEqual(u.lap, 18)
        self.assertTrue(u.two_stop)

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
        self.assertIn("Plan:", published[0]["radio_line"])
        self.assertNotIn("Stop confirmed", published[0]["radio_line"])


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

    def test_tick_catchup_only_newest_lap_speaks(self) -> None:
        spoke: list[int] = []

        def capture(radio, **kwargs):
            if kwargs.get("allow_speak") and radio and radio.get("speak"):
                spoke.append(int(radio.get("lap") or 0))

        source = mock.Mock()
        source.session_uid = "1"
        source.vehicle_idx = 0
        source.newest_completed_lap.return_value = 5
        source.lap_has_time = lambda _lap: True
        source.refresh_tables = lambda: None
        source.gap_for = lambda _lap: type("G", (), {"avg_delta_to_front_ms": 0, "avg_delta_to_leader_ms": 0})()
        progress = mock.Mock()
        progress.get.return_value = 3
        orch = LiveOrchestrator(source=source, progress=progress, emit=True)
        orch.last_telemetry = {"session_lifecycle": {"phase": "live_confirmed"}}

        def fake_process(lap: int):
            return type(
                "PR",
                (),
                {
                    "lap_number": lap,
                    "state": {},
                    "decision": {"action": "STAY_OUT"},
                    "strategy": {"available": True, "call": "STAY_OUT"},
                    "forecast": {},
                    "new_plan_event": {"kind": "phase5_new_plan"} if lap == 4 else None,
                    "radio": {"lap": lap, "speak": True, "radio_line": f"line {lap}", "radio_code": "stay"},
                },
            )()

        with mock.patch.object(orch, "process_completed_lap", side_effect=fake_process):
            with mock.patch("telemetry.live_race_engineer.fetch_live_telemetry", return_value={}):
                with mock.patch("telemetry.live_race_engineer.read_brief", return_value=empty_brief()):
                    with mock.patch("telemetry.live_race_engineer.publish_radio", side_effect=capture):
                        with mock.patch("telemetry.live_race_engineer.radio_from_completed") as rfc:
                            rfc.side_effect = lambda result, *a, **k: result.radio
                            with mock.patch(
                                "telemetry.new_plan_radio_publish.maybe_publish_new_plan_radio",
                            ):
                                orch.tick()
        self.assertEqual(spoke, [5])


class PublishRadioTests(unittest.TestCase):
    def test_publish_radio_mutes_when_allow_speak_false(self) -> None:
        with mock.patch("telemetry.live_race_engineer.commit_radio") as commit:
            with mock.patch("telemetry.live_race_engineer.publish_live_message") as live:
                publish_radio({"lap": 4, "speak": True, "radio_line": "test"}, kind="lap_radio", allow_speak=False)
        self.assertTrue(commit.call_args[0][0].get("speak"))
        live.assert_not_called()

    def test_stop_lap_suppress_feed_still_commits_pit_spoke_brief(self) -> None:
        radio = {
            "lap": 13,
            "speak": True,
            "radio_code": "pit_window:strategy_update",
            "radio_line": "Strategy update.",
            "window_radio": {"announced": "approaching", "first": 1, "last": 2, "target": 1},
        }
        with mock.patch("telemetry.live_race_engineer.commit_radio") as commit:
            with mock.patch("telemetry.live_race_engineer.publish_live_message") as live:
                publish_radio(radio, kind="lap_radio", suppress_feed=True)
        commit.assert_called_once()
        self.assertEqual(commit.call_args[0][0]["window_radio"]["announced"], "approaching")
        live.assert_not_called()

    def test_strategy_publish_does_not_clobber_brief(self) -> None:
        with mock.patch("telemetry.live_race_engineer.commit_radio") as commit:
            with mock.patch("telemetry.live_race_engineer.publish_live_message"):
                with mock.patch("telemetry.live_race_engineer.orchestrate", return_value={"planner": "rules", "text": "Stop", "clips": []}):
                    publish_radio(
                        {"lap": 9, "speak": True, "radio_line": "Stop confirmed.", "radio_code": "strategy:new_plan"},
                        kind="strategy",
                    )
        commit.assert_not_called()


class CopyThatConfirmTests(unittest.TestCase):
    def test_copy_restates_two_stop_laps(self) -> None:
        from telemetry.voice_talkback.driver_intent import record_two_stop_driver_intent

        telem, brief = build_eval_fixture()
        ctx = build_context(telem, brief)
        record_two_stop_driver_intent(
            str(telem["session_uid"]),
            facts={
                "two_stop": True,
                "candidate": {"pit_laps": [20, 24]},
            },
            question="two-stop",
            compound=None,
            language="en",
        )
        prior = understand("give me a two-stop strategy")
        ans = answer_text("copy that", ctx, previous=prior)
        self.assertIn("20", ans.text)
        self.assertIn("24", ans.text)
        self.assertIn("switching to the two-stop plan", ans.text.lower())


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


TWO_STOP_PHRASES = (
    "give me a two-stop strategy",
    "do a two-stop plan",
    "I want two stops",
    "run two stops",
    "let's do two stops",
)


class TwoStopDriverIntentTests(unittest.TestCase):
    def test_all_phrasings_return_model_two_stop(self) -> None:
        telem, brief = build_eval_fixture()
        ctx = build_context(telem, brief)
        for phrase in TWO_STOP_PHRASES:
            u = understand(phrase)
            ans = answer_text(phrase, ctx)
            self.assertIn("two-stop", ans.text.lower(), phrase)
            self.assertRegex(ans.text, r"\d+.*\d+", phrase)
            self.assertNotIn("Tell me the first stop lap", ans.text, phrase)
            if u.intent == "DRIVER_PIT_INTENT":
                self.assertIn("evaluate_stop_counterfactual", ",".join(ans.sources), phrase)


class EvalLockedPhrases(unittest.TestCase):
    def test_undercut_an_not_a(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=12)
        ans = answer_text("Can we undercut Verstappen?", build_context(telem, brief))
        self.assertRegex(ans.text, r"\bAn undercut\b")


if __name__ == "__main__":
    unittest.main()