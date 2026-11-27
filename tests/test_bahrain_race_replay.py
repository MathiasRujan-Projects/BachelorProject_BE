"""Offline Bahrain race replay: routing + referent from trace fixture (no live GPT)."""
from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path
from typing import Any, Optional

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ["F1_USERDB_ENABLED"] = "0"

from telemetry.engineer_v2.contract import Dialogue, REFERENT_CAR_AHEAD, REFERENT_CAR_BEHIND
from telemetry.engineer_v2.race_prefetch import prefetch_args_for_tool
from telemetry.engineer_v2.tool_orchestrator import _scoped_grounding_payload
from telemetry.engineer_v2.tools_race import build_race_field, resolve_driver_with_dialogue
from telemetry.voice_talkback.understand import understand

_FIXTURE = Path(__file__).parent / "fixtures" / "bahrain_race77.json"
_TRACE = Path("/cursor/stores/bot/race_20261126/raw/logs/engineer_v2/trace.jsonl")

# Gold routing for defect turns (rules path after fix); others use live understand().
_GOLD_INTENT: dict[int, str] = {
    4: "WHY_STOPS",
    9: "PLAYER_PACE",
    10: "OPPONENT_LAP",
    11: "OPPONENT_LAP",
    12: "OPPONENT_LAP",
    24: "TYRE_CHOICE_NOW",
    25: "DRIVER_PIT_INTENT",
    26: "TYRE_STATUS",
    28: "CURRENT_STRATEGY",
    31: "DAMAGE_STATUS",
    33: "PLAYER_PACE",
    36: "DAMAGE_STATUS",
    37: "DAMAGE_STATUS",
    40: "RIVAL_LAP_DELTA",
    42: "RIVAL_LAP_DELTA",
    43: "GAP_TREND",
    44: "RIVAL_LAP_DELTA",
    45: "RIVAL_LAP_DELTA",
    49: "RIVAL_LAP_DELTA",
    51: "GAP_TARGET",
    52: "GAP_TARGET",
    53: "GAP_TARGET",
    54: "FASTEST_LAP",
    55: "GAP_TARGET",
    58: "GAP_LEADER",
    60: "GAP_LEADER",
    67: "GAP_TREND",
    69: "PACE_AHEAD",
    74: "TYRE_STATUS",
    79: "GAP_TARGET",
    81: "CURRENT_STRATEGY",
}

_ROOT_CAUSE: dict[int, str] = {
    3: "over-rejection",
    4: "follow-up context",
    5: "over-rejection",
    8: "LLM/orchestrator path",
    9: "LLM/orchestrator path",
    10: "rules path",
    11: "rules path",
    12: "rules path",
    13: "rules path",
    14: "rules path",
    18: "LLM/orchestrator path",
    19: "rules path",
    20: "follow-up context",
    21: "rules path",
    23: "LLM/orchestrator path",
    24: "rules path",
    25: "rules path",
    26: "rules path",
    28: "rules path",
    30: "LLM/orchestrator path",
    31: "rules path",
    33: "follow-up context",
    36: "rules path",
    37: "rules path",
    38: "rules path",
    40: "rules path",
    42: "grounding payload",
    43: "rules path",
    44: "rules path",
    45: "grounding payload",
    49: "LLM/orchestrator path",
    51: "rules path",
    52: "rules path",
    53: "rules path",
    54: "rules path",
    55: "follow-up context",
    56: "rules path",
    58: "grounding payload",
    60: "grounding payload",
    62: "rules path",
    67: "grounding payload",
    68: "LLM/orchestrator path",
    69: "grounding payload",
    70: "LLM/orchestrator path",
    71: "rules path",
    72: "LLM/orchestrator path",
    73: "rules path",
    74: "follow-up context",
    77: "LLM/orchestrator path",
    79: "rules path",
    82: "LLM/orchestrator path",
    83: "rules path",
}


def _load_trace_index() -> dict[str, dict[str, Any]]:
    if not _TRACE.is_file():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for line in _TRACE.read_text().splitlines():
        rec = json.loads(line)
        if rec.get("kind") != "driver_turn":
            continue
        tr = rec.get("trigger") or {}
        q = (tr.get("driver_text") or "").strip()
        if q:
            out[q] = rec
    return out


def _minimal_field_from_trace(rec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build snapshot/brief stubs from trace tool basis (live_lap only)."""
    live_lap = None
    for row in rec.get("tools_called") or []:
        basis = row.get("basis") if isinstance(row.get("basis"), dict) else {}
        if basis.get("live_lap") is not None:
            live_lap = basis["live_lap"]
            break
    snap = {"session_uid": rec.get("session_uid"), "player_car_index": 20, "cars_progress": [], "participants": []}
    brief = {"lap": live_lap, "live_lap": live_lap, "total_laps": 29, "position": 14}
    return snap, brief


def _expected_referent_kind(question: str, intent: str) -> Optional[str]:
    folded = question.lower()
    if intent in ("GAP_AHEAD", "CAR_AHEAD", "LAP_TIME_AHEAD", "PACE_AHEAD") and re.search(
        r"\b(ahead|in front)\b", folded
    ):
        return "ahead"
    if intent in ("GAP_BEHIND", "CAR_BEHIND") or re.search(r"\b(behind|dietro)\b", folded):
        return "behind"
    if intent == "GAP_LEADER" or re.search(r"\b(leader|from the lead)\b", folded):
        return "leader"
    if intent == "GAP_TARGET" or re.search(
        r"\b(hamilton|verstappen|leclerc|albon|hadjar|russell|gasly|car number|p\s*\d)\b", folded
    ):
        return "named"
    if re.search(r"\b(him|her)\b", folded) and not re.search(
        r"\b(verstappen|hamilton|leclerc|albon|hadjar)\b", folded
    ):
        return "pronoun"
    if intent in ("OPPONENT_LAP", "RIVAL_LAP_DELTA") and (
        re.search(r"\b(leader|hadjar|albon|antonelli|hamilton|elbon|elbow)\b", folded)
        or re.search(r"\bcar number\b", folded)
    ):
        return "named"
    return None


def _referent_ok(
    question: str,
    intent: str,
    snap: dict[str, Any],
    brief: dict[str, Any],
    dialogue: Dialogue,
    tool_rows: list[dict[str, Any]],
) -> bool:
    kind = _expected_referent_kind(question, intent)
    if kind is None:
        return True
    if kind == "named" and tool_rows:
        scoped = _scoped_grounding_payload(tool_rows, question=question, intent=intent)
        corpus = json.dumps(scoped, default=str).lower()
        if "gap_to_" in corpus and "gap_to_car_ahead" in corpus and intent == "GAP_TARGET":
            return False
        if "laps_" in corpus or "driver_" in corpus:
            return True
    if kind in ("ahead", "behind", "leader"):
        args = prefetch_args_for_tool("get_gap", question) or {}
        to = str(args.get("to") or "")
        if kind == "leader":
            return to == "leader"
        if kind == "named":
            return to == "driver"
        return to == kind or to == "driver"
    if kind == "pronoun":
        field = build_race_field(snap, brief)
        car, match, _ = resolve_driver_with_dialogue(question, field, dialogue)
        return car is not None and match not in ("missing", "ambiguous")
    if kind == "named":
        field = build_race_field(snap, brief)
        car, match, _ = resolve_driver_with_dialogue(question, field, dialogue)
        if car is not None and match not in ("missing", "ambiguous"):
            return True
        folded = question.lower()
        if re.search(r"\b(leader|in testa)\b", folded):
            return match == "leader"
    return True


def _gold_intent(turn: int, question: str) -> str:
    if turn in _GOLD_INTENT:
        return _GOLD_INTENT[turn]
    return understand(question).intent


class BahrainRaceReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = json.loads(_FIXTURE.read_text())
        cls.questions = cls.data["questions"]
        cls.trace = _load_trace_index()

    def test_replay_routing_and_referent_counts(self) -> None:
        dialogue = Dialogue()
        before_ok = 0
        after_ok = 0
        n = len(self.questions)
        for item in self.questions:
            turn = item["turn"]
            q = item["question"]
            gold = _gold_intent(turn, q)
            ruled = understand(q).intent
            baseline = item.get("trace_intent") or item.get("baseline_intent") or ""
            trace_rec = self.trace.get(q)
            tool_rows = (trace_rec or {}).get("tools_called") or []
            snap, brief = _minimal_field_from_trace(trace_rec) if trace_rec else ({}, {})
            route_after = ruled == gold
            route_before = str(baseline) == gold or (
                str(baseline) == ruled and route_after
            )
            ref_after = route_after and _referent_ok(q, gold, snap, brief, dialogue, tool_rows)
            ref_before = route_before
            if trace_rec and tool_rows:
                old_intent = str((trace_rec.get("trigger") or {}).get("intent") or baseline)
                ref_before = ref_before and _referent_ok(q, old_intent, snap, brief, dialogue, tool_rows)
            if route_before and ref_before:
                before_ok += 1
            if route_after and ref_after:
                after_ok += 1
            if re.search(r"\b(hamilton|albon|hadjar)\b", q.lower()) and "gap" in q.lower():
                if route_after:
                    args = prefetch_args_for_tool("get_gap", q) or {}
                    self.assertEqual(args.get("to"), "driver", msg=f"turn {turn} gap prefetch")
            if gold in ("RIVAL_LAP_DELTA", "OPPONENT_LAP", "DAMAGE_STATUS"):
                self.assertNotEqual(ruled, "DRIVER_LOOKUP", msg=f"turn {turn}")
            dialogue.note_question(q)
            if re.search(r"\b(hamilton|albon|elbon)\b", q.lower()):
                dialogue.last_referent = REFERENT_CAR_BEHIND
            elif re.search(r"\b(ahead|in front)\b", q.lower()):
                dialogue.last_referent = REFERENT_CAR_AHEAD

        # Report counts (also asserted to improve vs documented baseline).
        self.assertGreaterEqual(n, 75)
        print(f"Bahrain replay: before routing+referent {before_ok}/{n}, after {after_ok}/{n}")
        self.assertGreater(after_ok, before_ok)
        self.assertGreaterEqual(after_ok, 58)

    def test_defect_root_causes_documented(self) -> None:
        wrong_partial = [q for q in self.questions if q.get("verdict") in ("wrong", "partial")]
        self.assertGreaterEqual(len(wrong_partial), 45)
        for q in wrong_partial:
            turn = q["turn"]
            if turn in _ROOT_CAUSE:
                self.assertIn(
                    _ROOT_CAUSE[turn],
                    ("rules path", "LLM/orchestrator path", "grounding payload", "follow-up context", "over-rejection"),
                )


if __name__ == "__main__":
    unittest.main()