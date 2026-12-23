"""Shanghai live race (30 Nov 2026) talkback polish regressions."""
from __future__ import annotations

import copy
import os
import unittest

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

_RULES_FAST_SAVED: str | None = None


def setUpModule() -> None:
    global _RULES_FAST_SAVED
    _RULES_FAST_SAVED = os.environ.get("F1_ENGINEER_V2_RULES_FAST")
    os.environ["F1_ENGINEER_V2_RULES_FAST"] = "1"


def tearDownModule() -> None:
    if _RULES_FAST_SAVED is None:
        os.environ.pop("F1_ENGINEER_V2_RULES_FAST", None)
    else:
        os.environ["F1_ENGINEER_V2_RULES_FAST"] = _RULES_FAST_SAVED


from scripts.eval_driver_questions import build_eval_fixture
from telemetry.engineer_v2.contract import Dialogue, LapRivalRef, RaceFacts
from telemetry.engineer_v2.tool_fallback import polish_driver_speech
from telemetry.spoken_text import normalize_raw_lap_times_in_text
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.fast_path import try_rules_fast_answer
from telemetry.voice_talkback.player_lap_speech import answer_rival_lap_delta
from telemetry.voice_talkback.proposal_pending import (
    clear_pending_store,
    get_pending,
    is_proposal_confirmation,
    set_pending_from_counterfactual,
)
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.understand import Understanding, understand


def _shanghai_field_frame():
    return {
        "telemetry": {
            "session_uid": 1,
            "player_car_index": 20,
            "session_time": 1000.0,
            "cars_progress_session_time": 1000.0,
            "player": {
                "vehicle_idx": 20,
                "position": 5,
                "race_number": 77,
                "last_lap_time_ms": 100722,
                "result_status": 2,
            },
            "cars_progress": [
                {
                    "index": 20,
                    "position": 5,
                    "race_number": 77,
                    "name": "BOTTAS",
                    "last_lap_time_ms": 100722,
                    "result_status": 2,
                },
                {
                    "index": 1,
                    "position": 4,
                    "race_number": 4,
                    "name": "NORRIS",
                    "last_lap_time_ms": 99435,
                    "result_status": 2,
                    "delta_to_leader_ms": 5000,
                },
                {
                    "index": 2,
                    "position": 6,
                    "race_number": 6,
                    "name": "HADJAR",
                    "last_lap_time_ms": 107011,
                    "result_status": 2,
                },
                {
                    "index": 99,
                    "position": 22,
                    "name": "LAST",
                    "last_lap_time_ms": 120000,
                    "result_status": 2,
                },
            ],
            "participants": [
                {"vehicle_idx": 20, "name": "BOTTAS", "race_number": 77},
                {"vehicle_idx": 1, "name": "NORRIS", "race_number": 4},
                {"vehicle_idx": 2, "name": "HADJAR", "race_number": 6},
                {"vehicle_idx": 99, "name": "LAST", "race_number": 99},
            ],
            "session_history_by_car": {
                20: {"laps": [{"lap_number": 10, "lap_time_ms": 100722}], "stints": []},
                1: {"laps": [{"lap_number": 10, "lap_time_ms": 99435}], "stints": []},
                2: {"laps": [{"lap_number": 10, "lap_time_ms": 107011}], "stints": []},
            },
        },
        "brief": {"lap": 9, "live_lap": 10, "position": 5},
        "shadow": {},
    }


class TwoStopConfirmPhraseTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_pending_store()

    def tearDown(self) -> None:
        clear_pending_store()

    def test_confirming_two_stop_with_pending(self) -> None:
        pending = {"two_stop": True, "pit_laps": [7, 13]}
        self.assertTrue(is_proposal_confirmation("I am confirming the two-stop strategy.", pending))
        self.assertTrue(is_proposal_confirmation("I confirm the two stops.", pending))
        self.assertTrue(is_proposal_confirmation("Confirming the two-stop.", pending))

    def test_confirming_applies_plan_not_repeat_proposal(self) -> None:
        telem, brief = build_eval_fixture()
        ctx = build_context(telem, brief)
        session_uid = str(ctx.session_uid)
        q1 = "Can we do a two-stop strategy?"
        first = answer_text(q1, ctx)
        self.assertEqual(first.intent, "PIT_PROPOSAL")
        self.assertIn("Confirm if you want", first.text)
        self.assertIsNotNone(get_pending(session_uid))

        q2 = "I am confirming the two-stop strategy."
        second = answer_text(q2, ctx, previous=understand(q1))
        self.assertEqual(second.intent, "PIT_PLAN_CONFIRM")
        self.assertNotIn("Confirm if you want", second.text)
        self.assertNotEqual(second.text.strip(), first.text.strip())


class PronounAndMineRoutingTests(unittest.TestCase):
    def test_utterance_intents(self) -> None:
        self.assertEqual(understand("What was mine on last lap?").intent, "PLAYER_LAP_HISTORY")
        self.assertEqual(
            understand("And what was the drivers behind me last lap?").intent,
            "OPPONENT_LAP",
        )
        self.assertEqual(
            understand("Was he faster than me on last lap?").intent,
            "RIVAL_LAP_DELTA",
        )

    def test_mine_last_lap_not_unknown_driver(self) -> None:
        frame = _shanghai_field_frame()
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = try_rules_fast_answer("What was mine on last lap?", ctx)
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertNotIn("not in this session", ans.text.lower())
        self.assertIn("1:40.722", ans.text)

    def test_drivers_behind_me_last_lap(self) -> None:
        frame = _shanghai_field_frame()
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = try_rules_fast_answer("And what was the drivers behind me last lap?", ctx)
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertNotIn("not in this session", ans.text.lower())
        self.assertIn("hadjar", ans.text.lower())

    def test_he_follow_up_resolves_named_rival(self) -> None:
        frame = _shanghai_field_frame()
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        dlg = Dialogue()
        dlg.last_lap_rival = LapRivalRef(vehicle_idx=1, name="NORRIS", race_number=4)
        dlg.last_understood_intent = "OPPONENT_LAP"
        ans = answer_rival_lap_delta(
            ctx,
            "Was he faster than me on last lap?",
            Understanding("RIVAL_LAP_DELTA", follow_up=True),
            dialogue=dlg,
        )
        self.assertNotIn("not in this session", ans.text.lower())
        self.assertIn("norris", ans.text.lower())


class SpokenScrubTests(unittest.TestCase):
    def test_c3_tyres_replaced_in_llm_polish(self) -> None:
        raw = "We plan to stop on lap 10 for C3 tyres; the pit window is open from lap 8 to lap 12."
        strategy = {"cost_basis": {"tyre_labels": {"18": "mediums"}}}
        out = polish_driver_speech(raw, RaceFacts(), strategy=strategy)
        self.assertNotRegex(out, r"\bC3\b")
        self.assertIn("medium", out.lower())

    def test_raw_second_lap_hyphen_scrubbed(self) -> None:
        raw = "Norris did a 99.435-second last lap while you did 1:40.722 last lap."
        fixed = normalize_raw_lap_times_in_text(raw)
        self.assertIn("1:39.435", fixed)
        self.assertNotIn("99.435-second", fixed)


class HajarSttAliasTests(unittest.TestCase):
    def test_hajar_compare_last_laps(self) -> None:
        frame = _shanghai_field_frame()
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = try_rules_fast_answer("Compare my last lap to Hajar's last lap.", ctx)
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertIn("hadjar", ans.text.lower())
        self.assertNotIn("not in this session", ans.text.lower())

    def test_hajar_delta_question(self) -> None:
        frame = _shanghai_field_frame()
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = try_rules_fast_answer("What is the delta between my last lap and Hajar?", ctx)
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertIn("hadjar", ans.text.lower())


if __name__ == "__main__":
    unittest.main()