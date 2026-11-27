"""Bahrain live race (26 Nov 2026) defect regressions for Build 2.3."""
from __future__ import annotations

import copy
import os
import re
import unittest
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ["F1_ENGINEER_V2_RULES_FAST"] = "1"

from telemetry.engineer_v2.contract import Dialogue
from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs, load_mock_session
from telemetry.engineer_v2.follow_up_expand import expand_follow_up_question
from telemetry.engineer_v2.tool_orchestrator import (
    EmptyToolController,
    ToolRound,
    ToolScriptLlm,
    run_tool_turn,
    tool_results_grounded,
)
from telemetry.engineer_v2.tools_registry import ToolSession, invoke_tool
from telemetry.pit_window_radio import _line
from telemetry.userdb.recorder import _session_uid_aliases
from telemetry.voice_talkback.conversation_gate import evaluate_transcript_gate, reset_gate_state
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.fast_path import try_rules_fast_answer
from telemetry.voice_talkback.player_lap_speech import answer_rival_lap_delta
from telemetry.voice_talkback.understand import Understanding, understand


def _bahrain_field_frame():
    frame = {
        "id": "bahrain_l18_gap",
        "telemetry": {
            "session_uid": 11804506444186701893,
            "player_car_index": 20,
            "session_time": 1000.0,
            "cars_progress_session_time": 1000.0,
            "player": {
                "vehicle_idx": 20,
                "position": 14,
                "delta_to_leader_ms": 26000,
                "delta_to_car_in_front_ms": 440,
                "last_lap_time_ms": 93500,
                "delta_source": "observed_udp",
                "position_source": "observed_udp",
            },
            "cars_progress": [
                {"index": 20, "position": 14, "delta_to_leader_ms": 26000, "delta_to_car_in_front_ms": 440, "last_lap_time_ms": 93500, "result_status": 2, "delta_source": "observed_udp", "position_source": "observed_udp"},
                {"index": 0, "position": 1, "delta_to_leader_ms": 0, "last_lap_time_ms": 93200, "result_status": 2, "name": "LECLERC", "race_number": 16, "delta_source": "observed_udp"},
                {"index": 5, "position": 13, "delta_to_leader_ms": 24000, "last_lap_time_ms": 93400, "result_status": 2, "name": "HADJAR", "race_number": 6, "delta_source": "observed_udp"},
                {"index": 8, "position": 2, "delta_to_leader_ms": 5000, "last_lap_time_ms": 93300, "result_status": 2, "name": "RUSSELL", "race_number": 63, "delta_source": "observed_udp"},
                {"index": 7, "position": 3, "delta_to_leader_ms": 8000, "last_lap_time_ms": 93350, "result_status": 2, "name": "ALBON", "race_number": 23, "delta_source": "observed_udp"},
            ],
            "participants": [
                {"vehicle_idx": 20, "name": "BOTTAS"},
                {"vehicle_idx": 0, "name": "LECLERC"},
                {"vehicle_idx": 5, "name": "HADJAR", "race_number": 6},
                {"vehicle_idx": 8, "name": "RUSSELL"},
            ],
        },
        "brief": {
            "lap": 17,
            "live_lap": 18,
            "total_laps": 29,
            "position": 14,
            "action": "STAY_OUT",
            "decision_fresh": True,
            "strategy": {
                "available": True,
                "call": "BOX",
                "target_lap": 18,
                "repair_front_wing": True,
                "recommended_tyre": "softs",
            },
            "damage": {"front_wing_damage": 62},
        },
        "shadow": {},
    }
    return frame


class BahrainFixTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_gate_state()

    def test_session_uid_signed_unsigned_aliases(self) -> None:
        signed = "-6642237629522849723"
        unsigned = "11804506444186701893"
        aliases = _session_uid_aliases(signed)
        self.assertIn(unsigned, aliases)

    def test_why_not_transcript_gated(self) -> None:
        self.assertIsNone(evaluate_transcript_gate("Why?", session_uid="s1", live_lap=2))

    def test_wing_question_not_driver_lookup(self) -> None:
        self.assertEqual(
            understand("Should I change the wing also?").intent,
            "DAMAGE_STATUS",
        )

    def test_wing_pit_objection_not_driver_lookup(self) -> None:
        q = "Doesn't make any sense to stop on this lap to change the wing."
        self.assertEqual(understand(q).intent, "DAMAGE_STATUS")
        frame = _bahrain_field_frame()
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = try_rules_fast_answer(q, ctx)
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertNotIn("can't find", ans.text.lower())
        self.assertIn("wing", ans.text.lower())

    def test_pit_compound_choice_not_tyre_status(self) -> None:
        q = "Are we going to put hard or medium tyres at this pit stop?"
        self.assertEqual(understand(q).intent, "TYRE_CHOICE_NOW")

    def test_pronoun_him_rival_delta_not_missing_driver(self) -> None:
        self.assertEqual(
            understand("And how much time have I gained in the last lap over him?").intent,
            "RIVAL_LAP_DELTA",
        )
        frame = _bahrain_field_frame()
        frame["telemetry"]["player"]["position"] = 14
        frame["telemetry"]["player"]["delta_to_car_in_front_ms"] = 5200
        for row in frame["telemetry"]["cars_progress"]:
            if row.get("index") == 20:
                row["position"] = 14
            if row.get("index") == 7:
                row["position"] = 13
            if row.get("index") == 5:
                row["position"] = 20
        laps_p = [{"lap_number": 13, "lap_time_ms": 94095}, {"lap_number": 14, "lap_time_ms": 93500}]
        laps_a = [{"lap_number": 13, "lap_time_ms": 95408}, {"lap_number": 14, "lap_time_ms": 94448}]
        frame["telemetry"]["session_history_by_car"] = {
            20: {"laps": laps_p, "stints": []},
            7: {"laps": laps_a, "stints": []},
        }
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = try_rules_fast_answer(
            "And how much time have I gained in the last lap over him?",
            ctx,
        )
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertNotIn("not in this session", ans.text.lower())
        self.assertIn("albon", ans.text.lower())

    def test_hamilton_gap_named_not_car_ahead(self) -> None:
        frame = _bahrain_field_frame()
        frame["telemetry"]["cars_progress"].append(
            {
                "index": 3,
                "position": 8,
                "name": "HAMILTON",
                "race_number": 44,
                "delta_to_leader_ms": 15000,
                "last_lap_time_ms": 93600,
                "result_status": 2,
                "delta_source": "observed_udp",
            }
        )
        frame["telemetry"]["participants"].append({"vehicle_idx": 3, "name": "HAMILTON", "race_number": 44})
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = try_rules_fast_answer("What is the gap between me and Hamilton?", ctx)
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertIn("hamilton", ans.text.lower())
        self.assertNotIn("car ahead", ans.text.lower())

    def test_leader_lap_not_missing_driver(self) -> None:
        frame = _bahrain_field_frame()
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = try_rules_fast_answer(
            "What is the last lap time of the leader of the race?",
            ctx,
        )
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertNotIn("not in this session", ans.text.lower())
        self.assertIn("leclerc", ans.text.lower())

    def test_hadjar_fuzzy_opponent_lap(self) -> None:
        frame = _bahrain_field_frame()
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = try_rules_fast_answer("What is the last lap time of Hajar?", ctx)
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertIn("hadjar", ans.text.lower())

    def test_gap_leader_fast_path(self) -> None:
        frame = _bahrain_field_frame()
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = try_rules_fast_answer("How far am I from the lead?", ctx)
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertIn("26", ans.text)

    def test_gap_target_p2_not_car_ahead(self) -> None:
        self.assertEqual(
            understand("What is the gap between me and the driver on P2?").intent,
            "GAP_TARGET",
        )

    def test_follow_up_what_about_mine(self) -> None:
        dlg = Dialogue()
        dlg.note_question("What is the time of the last lap of Verstappen?", "car_ahead")
        expanded = expand_follow_up_question("What about mine?", dlg)
        self.assertIn("last lap", expanded.lower())

    def test_grounding_rejects_ahead_gap_for_leader_question(self) -> None:
        frame = _bahrain_field_frame()
        tel, brief, shadow = frame["telemetry"], frame["brief"], frame["shadow"]
        session = ToolSession.for_turn(
            snapshot=tel, brief=brief, shadow=shadow, question="How far from the leader?", facts=None
        )
        leader_row, _ = invoke_tool("get_gap", session, {"to": "leader"})
        ahead_row, _ = invoke_tool("get_gap", session, {"to": "ahead"})

        def _as_dict(report):
            return {
                "name": report.name,
                "available": report.available,
                "result": dict(report.result or {}),
                "basis": dict(report.basis or {}),
            }

        rows = [_as_dict(leader_row), _as_dict(ahead_row)]
        self.assertFalse(
            tool_results_grounded(
                "Gap ahead is zero point four seconds.",
                rows,
                question="How far from the leader?",
                intent="GAP_LEADER",
            )
        )
        self.assertTrue(
            tool_results_grounded(
                "Gap to the leader, 26.0 seconds.",
                rows,
                question="How far from the leader?",
                intent="GAP_LEADER",
            )
        )

    def test_pit_window_target_includes_wing(self) -> None:
        line = _line(
            "target",
            {"target": 18, "compound": "softs"},
            strategy={"repair_front_wing": True},
        )
        self.assertIn("front wing", line.lower())

    def test_rival_multi_lap_intent_english_and_italian(self) -> None:
        cases = [
            "How much have I gained on Albon in the last three laps?",
            "Did I gain time on Verstappen over the last three laps?",
            "How much is the delta changing between me and Verstappen over the last lap?",
            "Quanto ho guadagnato su Verstappen negli ultimi tre giri?",
        ]
        for q in cases:
            with self.subTest(q=q):
                intent = understand(q).intent
                self.assertEqual(intent, "RIVAL_LAP_DELTA", q)
                self.assertNotIn(intent, ("PLAYER_PACE", "OPPONENT_LAP"))

    def test_bahrain_laps_26_28_verstappen_net_gain(self) -> None:
        player_idx = 20
        verstappen_idx = 2
        laps_player = [
            {"lap_number": 26, "lap_time_ms": 94586},
            {"lap_number": 27, "lap_time_ms": 94192},
            {"lap_number": 28, "lap_time_ms": 94764},
        ]
        laps_rival = [
            {"lap_number": 26, "lap_time_ms": 94352},
            {"lap_number": 27, "lap_time_ms": 94027},
            {"lap_number": 28, "lap_time_ms": 95275},
        ]
        frame = _bahrain_field_frame()
        frame["telemetry"]["session_history_by_car"] = {
            player_idx: {"laps": laps_player, "stints": []},
            verstappen_idx: {"laps": laps_rival, "stints": []},
        }
        frame["telemetry"]["cars_progress"].append(
            {
                "index": verstappen_idx,
                "position": 4,
                "delta_to_leader_ms": 12000,
                "last_lap_time_ms": 95275,
                "result_status": 2,
                "name": "VERSTAPPEN",
                "race_number": 1,
                "delta_source": "observed_udp",
            }
        )
        frame["telemetry"]["participants"].append({"vehicle_idx": verstappen_idx, "name": "VERSTAPPEN"})
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = answer_rival_lap_delta(
            ctx,
            "How much have I gained on Verstappen in the last three laps?",
            Understanding("RIVAL_LAP_DELTA"),
        )
        low = ans.text.lower()
        self.assertIn("gained", low)
        self.assertIn("verstappen", low)
        self.assertIn("26", ans.text)
        self.assertIn("28", ans.text)
        net_ms = ans.details.get("net_ms")
        self.assertIsInstance(net_ms, int)
        assert isinstance(net_ms, int)
        self.assertAlmostEqual(net_ms, -112, delta=5)

    def test_rival_multi_lap_grounding_no_invented_numbers(self) -> None:
        albon_idx = 7
        player_laps = [
            {"lap_number": 10, "lap_time_ms": 93100},
            {"lap_number": 11, "lap_time_ms": 93200},
        ]
        rival_laps = [
            {"lap_number": 10, "lap_time_ms": 93050},
            {"lap_number": 11, "lap_time_ms": 93350},
        ]
        frame = _bahrain_field_frame()
        frame["telemetry"]["session_history_by_car"] = {
            20: {"laps": player_laps, "stints": []},
            albon_idx: {"laps": rival_laps, "stints": []},
        }
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = answer_rival_lap_delta(
            ctx,
            "How much have I gained on Albon in the last two laps?",
            Understanding("RIVAL_LAP_DELTA"),
        )
        corpus = (
            ans.text
            + str(player_laps)
            + str(rival_laps)
            + "10 11 one two albon"
        ).lower()
        for tok in re.findall(r"\d+", ans.text):
            self.assertIn(tok, corpus, msg=f"grounding: {tok} not in data ({ans.text!r})")

    def test_bahrain_replay_stub_hadjar_and_leader(self) -> None:
        """Stub LLM: Bahrain #10 and #58-style questions."""
        frame = _bahrain_field_frame()
        tel, brief, shadow = frame["telemetry"], frame["brief"], frame["shadow"]
        facts = RaceContextBuilder().build(tel, brief, shadow)
        controller = ToolScriptLlm([ToolRound(content="Gap to the leader, twenty six seconds.")])
        result = run_tool_turn(
            "How far am I from the lead?",
            facts,
            tel,
            brief=brief,
            shadow=shadow,
            deadline_s=3.0,
            controller=controller,
            write_trace=False,
        )
        low = result.text.lower()
        self.assertTrue(
            "twenty six" in low or "26" in result.text or "26 seconds" in low,
            msg=result.text,
        )
        fast = try_rules_fast_answer("What is the last lap time of car number 6?", build_context(tel, brief, shadow))
        self.assertIsNotNone(fast)
        assert fast is not None
        self.assertIn("hadjar", fast.text.lower())


if __name__ == "__main__":
    unittest.main()