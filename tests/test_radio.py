"""Radio importance, brief, and offline answers."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.race_brief import (  # noqa: E402
    append_note,
    plan_radio,
    plan_track_decision,
    read_brief,
    rewind_brief,
    write_brief,
)
from telemetry.test_race import build_test_race, commit_test_lap, public_test_race  # noqa: E402
from telemetry.radio_importance import (  # noqa: E402
    gap_behind_ms,
    gap_closed_ms,
    push_gap_sample,
    score_importance,
    speak_allowed,
)
from telemetry.radio_voice import (  # noqa: E402
    engineer_instructions,
    keep_phrased,
    local_reply,
    phrase_snapshot,
    session_body,
)


class ImportanceTests(unittest.TestCase):
    def test_tenth_off_is_quiet(self) -> None:
        hit = score_importance(action="STAY_OUT", delta_previous_ms=100)
        self.assertEqual(hit["score"], 1)
        self.assertEqual(hit["code"], "pace_noise")
        self.assertFalse(speak_allowed(hit, None))

    def test_car_behind_at_seven_seconds_is_a_two(self) -> None:
        hit = score_importance(
            action="STAY_OUT",
            gap_behind_ms=7000,
            gap_behind_gained_ms=400,
        )
        self.assertEqual(hit["score"], 2)
        self.assertEqual(hit["code"], "behind_gain")
        self.assertFalse(speak_allowed(hit, None))

    def test_closing_car_behind_is_a_four(self) -> None:
        hit = score_importance(
            action="STAY_OUT",
            gap_behind_ms=2800,
            gap_behind_gained_ms=400,
        )
        self.assertEqual(hit["score"], 4)
        self.assertEqual(hit["code"], "behind_close")
        self.assertTrue(speak_allowed(hit, None))

    def test_pace_holding_can_postpone_the_stop(self) -> None:
        hit = score_importance(
            action="STAY_OUT",
            wear_delta=1.6,
            tyre_age=11,
            pace_delta_ms=40,
        )
        self.assertEqual(hit["score"], 4)
        self.assertEqual(hit["code"], "pace_hold")
        self.assertIn("wait on the stop", hit["line"])

    def test_same_reason_does_not_speak_again(self) -> None:
        hit = score_importance(action="BOX")
        self.assertEqual(hit["score"], 5)
        self.assertTrue(speak_allowed(hit, None))
        self.assertFalse(speak_allowed(hit, {"code": "box", "score": 5}))

    def test_new_reason_speaks_again(self) -> None:
        box = score_importance(action="BOX")
        wing = score_importance(action="BOX", repair_reasons=["Front wing 34%"])
        self.assertEqual(wing["score"], 5)
        self.assertTrue(wing["code"].startswith("repair:"))
        self.assertTrue(speak_allowed(wing, {"code": box["code"], "score": 5}))

    def test_tyres_past_the_cut_are_a_five(self) -> None:
        hit = score_importance(action="STAY_OUT", wear_delta=2.4, tyre_age=14, pace_delta_ms=40)
        self.assertEqual(hit["code"], "tyres_limit")
        self.assertEqual(hit["score"], 5)

    def test_pit_window_is_a_four(self) -> None:
        hit = score_importance(
            action="STAY_OUT",
            gap_ahead_ms=16000,
            gap_ahead_closed_ms=500,
        )
        self.assertEqual(hit["code"], "window")
        self.assertEqual(hit["score"], 4)

    def test_gap_behind_uses_the_car_one_place_back(self) -> None:
        tel = {
            "race_state": {"position": 4},
            "cars_progress": [
                {"position": 4, "delta_to_car_in_front_ms": 500},
                {"position": 5, "delta_to_car_in_front_ms": 7000},
            ],
        }
        self.assertEqual(gap_behind_ms(tel), 7000)
        self.assertIsNone(gap_behind_ms({"cars_progress": []}))

    def test_push_is_spoken_once_and_does_not_repeat_next_lap(self) -> None:
        first = plan_radio({}, lap=14, live_lap=15, action="PUSH")
        self.assertTrue(first["speak"])
        self.assertEqual(first["radio_code"], "push")
        self.assertEqual(first["radio_line"], "Push now. Maximum pace.")
        second = plan_radio(first, lap=15, live_lap=16, action="PUSH")
        self.assertFalse(second["speak"])
        self.assertEqual(second["radio_code"], "push")

    def test_manage_is_not_repeated_across_a_one_lap_tie(self) -> None:
        first = plan_radio({}, lap=2, live_lap=3, action="MANAGE_TYRES")
        self.assertTrue(first["speak"])
        self.assertEqual(first["radio_code"], "manage_tyres")
        quiet = plan_radio(first, lap=3, live_lap=4, action="STAY_OUT")
        self.assertFalse(quiet["speak"])
        back = plan_radio(quiet, lap=4, live_lap=5, action="MANAGE_TYRES")
        self.assertFalse(back["speak"])

    def test_the_same_gap_band_stays_quiet_until_the_car_is_closer(self) -> None:
        brief = plan_radio({}, lap=1, live_lap=2, action="STAY_OUT", gap_behind_ms=3400)
        brief = plan_radio(brief, lap=2, live_lap=3, action="STAY_OUT", gap_behind_ms=2900)
        self.assertTrue(brief["speak"])
        self.assertEqual(brief["radio_code"], "behind_close")
        held = plan_radio(brief, lap=3, live_lap=4, action="STAY_OUT", gap_behind_ms=2700)
        self.assertFalse(held["speak"])
        self.assertEqual(held["radio_code"], "behind_close")
        # 1.4 s is the next tighter band and is still outside a fight.
        closer = plan_radio(held, lap=4, live_lap=5, action="STAY_OUT", gap_behind_ms=1400)
        self.assertTrue(closer["speak"])
        self.assertEqual(closer["radio_code"], "behind_close")

    def test_a_push_is_not_muted_by_an_earlier_gap_warning(self) -> None:
        brief = plan_radio({}, lap=1, live_lap=2, action="STAY_OUT", gap_behind_ms=3200)
        brief = plan_radio(brief, lap=2, live_lap=3, action="STAY_OUT", gap_behind_ms=2700)
        self.assertEqual(brief["radio_code"], "behind_close")
        pushed = plan_radio(brief, lap=3, live_lap=4, action="PUSH", gap_behind_ms=2500)
        self.assertTrue(pushed["speak"])
        self.assertEqual(pushed["radio_code"], "push")

    def test_a_far_pit_window_waits_while_a_new_push_is_said(self) -> None:
        strategy = {
            "available": True,
            "pit_window": {"first_lap": 24, "last_lap": 24, "laps": [24]},
            "target_lap": 24,
            "recommended_tyre": "softs",
            "call_reason": "in_or_before_window",
            "call": "STAY_OUT",
        }
        first = plan_radio({}, lap=14, live_lap=15, action="PUSH", strategy=strategy)
        self.assertEqual(first["radio_code"], "push")
        self.assertTrue(first["speak"])
        nxt = plan_radio(first, lap=15, live_lap=16, action="STAY_OUT", strategy=strategy)
        self.assertFalse(nxt["speak"])
        near = plan_radio(nxt, lap=21, live_lap=22, action="STAY_OUT", strategy=strategy)
        self.assertTrue(near["speak"])
        self.assertEqual(near["radio_code"], "pit_window:approaching")

    def test_taking_the_lead_is_one_call(self) -> None:
        brief = plan_radio({}, lap=7, live_lap=8, action="STAY_OUT", position=2)
        lead = plan_radio(brief, lap=8, live_lap=9, action="STAY_OUT", position=1)
        self.assertTrue(lead["speak"])
        self.assertEqual(lead["radio_code"], "position_lead")
        again = plan_radio(lead, lap=9, live_lap=10, action="STAY_OUT", position=1)
        self.assertFalse(again["speak"])

    def test_a_tenth_is_still_not_worth_saying(self) -> None:
        brief = plan_radio({}, lap=4, live_lap=5, action="STAY_OUT", delta_previous_ms=120, pace_delta_ms=80)
        self.assertFalse(brief["speak"])
        self.assertLess(brief["importance"], 4)

    def test_gap_history_measures_time_gained(self) -> None:
        history = []
        for lap, behind in ((1, 7400), (2, 7200), (3, 7000)):
            history = push_gap_sample(history, lap, None, behind)
        self.assertEqual(gap_closed_ms(history, "behind_ms"), 400)

    def test_urgent_box_outranks_fuel_critical(self) -> None:
        hit = score_importance(action="BOX", fuel_margin_laps=-2.5)
        self.assertEqual(hit["code"], "box")
        self.assertEqual(hit["score"], 5)
        self.assertTrue(any(r.get("code") == "fuel_critical" for r in hit["reasons"]))

    def test_two_compound_window_closing_still_speaks_box(self) -> None:
        strategy = {
            "available": True,
            "box_this_lap": True,
            "call": "BOX",
            "call_reason": "window_closing",
            "mandatory_stop": True,
        }
        brief = plan_radio(
            {},
            lap=21,
            live_lap=22,
            action="BOX",
            strategy=strategy,
            forecast={"available": True, "fuel_margin_laps": 4.0},
        )
        self.assertEqual(brief["radio_code"], "box")
        self.assertIn("Box, box", brief["radio_line"])

    def test_box_now_cheaper_first_lap_spoken_mandatory_plan_flag(self) -> None:
        strategy = {
            "available": True,
            "box_this_lap": True,
            "call": "BOX",
            "call_reason": "box_now_cheaper",
            "mandatory_stop": True,
            "cost_basis": {"current_compound": 18},
        }
        brief = plan_radio(
            {},
            lap=41,
            live_lap=42,
            action="BOX",
            strategy=strategy,
            forecast={"available": True, "fuel_margin_laps": 4.0},
        )
        self.assertEqual(brief["radio_code"], "box")
        self.assertIn("Box, box", brief["radio_line"])
        again = plan_radio(
            brief,
            lap=42,
            live_lap=43,
            action="BOX",
            strategy=strategy,
            forecast={"available": True, "fuel_margin_laps": 4.0},
        )
        self.assertFalse(again["speak"])

    def test_box_now_cheaper_reminder_after_two_laps(self) -> None:
        strategy = {
            "available": True,
            "box_this_lap": True,
            "call": "BOX",
            "call_reason": "box_now_cheaper",
            "mandatory_stop": True,
            "cost_basis": {"current_compound": 18},
        }
        brief = plan_radio(
            {},
            lap=41,
            live_lap=42,
            action="BOX",
            strategy=strategy,
        )
        self.assertTrue(brief["speak"])
        brief = plan_radio(brief, lap=42, live_lap=43, action="BOX", strategy=strategy)
        self.assertFalse(brief["speak"])
        reminded = plan_radio(brief, lap=43, live_lap=44, action="BOX", strategy=strategy)
        self.assertEqual(reminded["radio_code"], "box")
        self.assertTrue(reminded["speak"])

    def test_no_pace_hold_while_phase5_is_box(self) -> None:
        strategy = {
            "available": True,
            "call": "BOX",
            "call_reason": "box_now_cheaper",
            "box_this_lap": True,
        }
        hit = score_importance(
            action="MANAGE_TYRES",
            wear_delta=1.5,
            tyre_age=10,
            pace_delta_ms=50,
            phase5_call="BOX",
        )
        self.assertFalse(any(r.get("code") == "pace_hold" for r in hit["reasons"]))

    def test_mandatory_box_repeats_each_lap(self) -> None:
        strat = {
            "available": True,
            "box_this_lap": True,
            "call": "BOX",
            "call_reason": "mandatory",
            "mandatory_stop": True,
            "pit_window": {"first_lap": 35, "last_lap": 37, "laps": [35, 36, 37]},
            "cost_basis": {"current_compound": 16},
        }
        brief = {}
        spoken: list[int] = []
        for lap in (35, 36, 37):
            brief = plan_radio(brief, lap=lap, live_lap=lap + 1, action="BOX", strategy=strat)
            if brief.get("speak") and brief.get("radio_code") == "box":
                spoken.append(lap)
        self.assertEqual(spoken, [35, 36, 37])

    def test_monaco_r5_box_now_episode_matches_replay(self) -> None:
        """r5_monaco_pit_real: box_now_cheaper BOX laps 35-37; radio box on 35 and 37 only."""
        strat = {
            "available": True,
            "box_this_lap": True,
            "call": "BOX",
            "call_reason": "box_now_cheaper",
            "mandatory_stop": True,
            "pit_window": {"first_lap": 35, "last_lap": 37, "laps": [35, 36, 37]},
            "target_lap": 37,
            "cost_basis": {"current_compound": 16},
        }
        brief = {}
        spoken: list[int] = []
        for lap in (35, 36, 37):
            brief = plan_radio(brief, lap=lap, live_lap=lap + 1, action="BOX", strategy=strat)
            if brief.get("speak") and brief.get("radio_code") == "box":
                spoken.append(lap)
        self.assertEqual(spoken, [35, 37])

    def test_optional_window_box_is_not_spoken_as_box_this_lap(self) -> None:
        strategy = {
            "available": True,
            "box_this_lap": True,
            "call": "BOX",
            "call_reason": "window_closing",
            "mandatory_stop": False,
        }
        brief = plan_radio(
            {},
            lap=22,
            live_lap=23,
            action="BOX",
            strategy=strategy,
            forecast={"available": True, "fuel_margin_laps": 4.0},
        )
        self.assertNotEqual(brief["radio_code"], "box")

    def test_cliff_box_without_usable_strategy_speaks_box_over_fuel(self) -> None:
        brief = plan_radio(
            {},
            lap=63,
            live_lap=64,
            action="BOX",
            strategy={"available": False, "reason": "no clean lap"},
            forecast={"available": True, "fuel_margin_laps": -2.0},
        )
        self.assertEqual(brief["radio_code"], "box")
        self.assertIn("Box, box", brief["radio_line"])
        self.assertTrue(brief["speak"])

    def test_sc_box_radio_is_not_a_green_flag_window_call(self) -> None:
        sc = {
            "available": True,
            "action": "BOX",
            "period": "sc",
            "reason": "sc_gain",
            "compound": "C3",
        }
        brief = plan_track_decision({}, sc)
        self.assertEqual(brief["radio_code"], "track:decision:BOX")
        self.assertEqual(brief["importance"], 5)
        self.assertTrue(brief["speak"])
        self.assertIn("Box, box", brief["radio_line"])
        nxt = plan_radio(
            brief,
            lap=17,
            live_lap=18,
            action="MANAGE_FUEL",
            forecast={"available": True, "fuel_margin_laps": -2.8},
        )
        self.assertNotEqual(nxt["radio_code"], "track:decision:BOX")
        self.assertIn(nxt["radio_code"], ("fuel_critical", "manage_fuel"))


class BriefTests(unittest.TestCase):
    def test_plan_then_note_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "race_brief.json"
            planned = plan_radio(
                {},
                lap=12,
                live_lap=13,
                session_uid=99,
                vehicle_idx=21,
                action="STAY_OUT",
                delta_previous_ms=100,
            )
            self.assertFalse(planned["speak"])
            write_brief(planned, path)
            noted = append_note("Fronts are gone", path)
            self.assertEqual(noted["driver_notes"][-1]["text"], "Fronts are gone")
            again = plan_radio(read_brief(path), lap=13, live_lap=14, action="BOX")
            self.assertTrue(again["speak"])
            self.assertEqual(again["driver_notes"][-1]["text"], "Fronts are gone")
            self.assertFalse(speak_allowed({"score": 5, "code": again["radio_code"]}, again["last_spoken"]))

    def test_flashback_forgets_later_laps_and_keeps_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "race_brief.json"
            brief = plan_radio({}, lap=12, live_lap=13, session_uid=99, vehicle_idx=21, action="STAY_OUT",
                               gap_ahead_ms=1500)
            brief = plan_radio(brief, lap=13, live_lap=14, session_uid=99, vehicle_idx=21, action="BOX",
                               gap_ahead_ms=1200)
            write_brief(brief, path)
            append_note("Fronts are gone", path)
            self.assertEqual(brief["last_spoken"]["lap"], 13)

            rewound = rewind_brief(12, path)
            self.assertIsNone(rewound["lap"])
            self.assertIsNone(rewound["action"])
            self.assertIsNone(rewound["last_spoken"])
            self.assertEqual([h["lap"] for h in rewound["gap_history"]], [12])
            self.assertEqual(rewound["driver_notes"][-1]["text"], "Fronts are gone")
            self.assertEqual(read_brief(path)["session_uid"], "99")

    def test_flashback_within_the_next_lap_keeps_the_brief(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "race_brief.json"
            write_brief(plan_radio({}, lap=12, live_lap=13, action="BOX"), path)
            self.assertEqual(rewind_brief(12, path)["action"], "BOX")


class ReplyTests(unittest.TestCase):
    def test_local_reply_repeats_the_stored_call(self) -> None:
        text = local_reply("should we box?", {"action": "STAY_OUT", "decision_reason": "pace is fine"})
        self.assertIn("STAY OUT", text)
        self.assertIn("pace is fine", text)

    def test_local_reply_does_not_invent_a_gap(self) -> None:
        text = local_reply("gap behind?", {"action": "STAY_OUT", "gaps": {}})
        self.assertIn("No gap behind", text)

    def test_local_reply_does_not_invent_a_setup_change(self) -> None:
        text = local_reply(
            "too much understeer",
            {
                "action": "STAY_OUT",
                "driver_controls": {
                    "brake_bias": 56,
                    "front_wing_aero": 8,
                    "differential_on_throttle": 55,
                    "differential_off_throttle": 50,
                    "recommended_adjustment": None,
                },
            },
        )
        self.assertIn("Understeer", text)
        self.assertIn("No setting recommendation", text)
        self.assertNotIn("plus", text.lower())

    def test_local_reply_reports_brake_bias_without_a_change(self) -> None:
        text = local_reply("brake bias?", {"driver_controls": {"brake_bias": 56, "recommended_adjustment": None}})
        self.assertIn("Brake bias 56", text)
        self.assertIn("No setting recommendation", text)

    def test_front_wing_is_a_pit_stop_change(self) -> None:
        text = local_reply("front wing aero?", {"driver_controls": {"front_wing_aero": 8, "recommended_adjustment": None}})
        self.assertIn("Front wing aero 8", text)
        self.assertIn("stop", text)
        self.assertNotIn("on track", text)

    def test_gap_question_hides_the_pit_call(self) -> None:
        brief = {
            "action": "BOX",
            "decision_reason": "tyres are done",
            "radio_line": "Box, box. This is the stop.",
            "gaps": {"behind_ms": 3000},
            "driver_controls": {"brake_bias": 56, "recommended_adjustment": None},
        }
        draft = local_reply("gap behind?", brief)
        snapshot = phrase_snapshot("gap behind?", brief, draft)
        self.assertNotIn("action", snapshot)
        self.assertNotIn("radio_line", snapshot)
        spoken = keep_phrased(
            "Gap behind 3.0 seconds. Box, box. Tyres are done.",
            draft,
            "gap behind?",
            brief,
        )
        self.assertEqual(spoken, draft)
        self.assertNotIn("box", spoken.lower())

    def test_front_wing_reply_cannot_invent_a_stop_change(self) -> None:
        brief = {
            "action": "BOX",
            "radio_line": "Box, box. This is the stop.",
            "driver_controls": {"front_wing_aero": 8, "recommended_adjustment": None},
        }
        draft = local_reply("front wing aero?", brief)
        spoken = keep_phrased(
            "Box, box. This is the stop. Front wing aero eight next stop.",
            draft,
            "front wing aero?",
            brief,
        )
        self.assertEqual(spoken, draft)
        self.assertIn("No setting recommendation", spoken)

    def test_understeer_reply_drops_an_added_box_call(self) -> None:
        brief = {
            "action": "BOX",
            "driver_controls": {"recommended_adjustment": None},
        }
        draft = local_reply("too much understeer", brief)
        spoken = keep_phrased(
            "Copy. Understeer. No setting recommendation. Box, box. This is the stop.",
            draft,
            "too much understeer",
            brief,
        )
        self.assertEqual(spoken, draft)

    def test_supplied_brake_bias_change_is_kept(self) -> None:
        brief = {
            "action": "BOX",
            "driver_controls": {"recommended_adjustment": "Brake bias forward one"},
        }
        draft = local_reply("rear locking under braking", brief)
        spoken = keep_phrased("Copy. Brake bias forward one.", draft, "rear locking under braking", brief)
        self.assertIn("Brake bias forward one", spoken)

    def test_box_question_keeps_the_stop_call(self) -> None:
        brief = {"action": "BOX", "decision_reason": "tyres are done", "radio_line": "Box, box. This is the stop."}
        draft = local_reply("should we box?", brief)
        snapshot = phrase_snapshot("should we box?", brief, draft)
        self.assertEqual(snapshot["action"], "BOX")
        spoken = keep_phrased("Box, box. Tyres are done. This is the stop.", draft, "should we box?", brief)
        self.assertIn("Box, box", spoken)

    def test_session_body_has_no_api_key(self) -> None:
        body = session_body()
        blob = str(body)
        script = engineer_instructions()
        self.assertNotIn("sk-", blob)
        self.assertIn("COGNITIVE LOAD MANAGEMENT", script)
        self.assertIn("get_race_brief", script)
        self.assertIn("DRIVER-ADJUSTABLE CAR SETTINGS", script)
        self.assertIn("Front wing angle can only be changed during a pit stop.", script)
        self.assertIn("Front wing aero angle is a pit-stop change", script)
        self.assertEqual(body["session"]["instructions"], script)
        self.assertEqual(body["session"]["model"], "gpt-realtime")
        self.assertEqual(body["session"]["tools"][0]["name"], "get_race_brief")
        self.assertIsNone(body["session"]["audio"]["input"]["turn_detection"])


class TestRaceTests(unittest.TestCase):
    def test_fifteen_laps_speak_only_on_a_new_call(self) -> None:
        race = build_test_race()
        self.assertEqual(len(race), 15)
        spoken = [row["lap"] for row in race if row["speak"]]
        self.assertEqual(spoken, [5, 8, 9, 10, 15])
        self.assertEqual(race[9]["action"], "BOX")
        self.assertIn("Box, box", race[9]["radio_line"])
        self.assertFalse(race[0]["speak"])
        self.assertFalse(race[5]["speak"])
        public = public_test_race()
        self.assertNotIn("brief", public["laps"][0])

    def test_future_margin_is_not_the_current_gap(self) -> None:
        brief = build_test_race()[8]["brief"]
        text = local_reply("in 5 laps how big is the margin going to be with car behind", brief)
        self.assertNotIn("3.2", text)
        self.assertIn("catches us inside five laps", text)

    def test_future_margin_uses_the_closing_rate(self) -> None:
        brief = build_test_race()[3]["brief"]
        text = local_reply("in 5 laps how big is the margin going to be with car behind", brief)
        self.assertIn("4.8", text)
        self.assertIn("five laps", text)
        self.assertNotIn("6.8", text)

    def test_current_gap_question_stays_current(self) -> None:
        brief = build_test_race()[8]["brief"]
        text = local_reply("gap behind?", brief)
        self.assertIn("3.2", text)

    def test_predicted_pace_changes_the_margin(self) -> None:
        brief = build_test_race()[3]["brief"]
        brief["predictions"] = {"next_lap_time_ms": 79000, "naive_next_lap_time_ms": 80000}
        text = local_reply("in five laps what is the gap behind", brief)
        self.assertIn("9.8", text)

    def test_decision_engine_payload_still_feeds_pace_qa(self) -> None:
        from tests.test_decision_engine import _decide, _pred, _s

        d = _decide(_s(8), _pred(next_lap_time_ms=79_000.0, naive_next_lap_time_ms=80_000.0))
        brief = build_test_race()[3]["brief"]
        brief["predictions"] = {
            "next_lap_time_ms": d["predictions"]["next_lap_time_ms"],
            "naive_next_lap_time_ms": d["predictions"]["naive_next_lap_time_ms"],
        }
        text = local_reply("in five laps what is the gap behind", brief)
        self.assertIn("9.8", text)

    def test_forecast_reply_cannot_fall_back_to_the_current_gap(self) -> None:
        brief = build_test_race()[8]["brief"]
        question = "in 5 laps how big is the margin going to be with car behind"
        draft = local_reply(question, brief)
        spoken = keep_phrased("Car behind is 3.2 seconds.", draft, question, brief)
        self.assertEqual(spoken, draft)
        self.assertNotIn("3.2", spoken)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "race_brief.json"
            saved = commit_test_lap(10, path)
            self.assertTrue(saved["speak"])
            stored = read_brief(path)
            self.assertEqual(stored["lap"], 10)
            self.assertEqual(stored["action"], "BOX")
            self.assertIsNone(stored["driver_controls"]["recommended_adjustment"])


if __name__ == "__main__":
    unittest.main()
