#!/usr/bin/env python3
"""Mathias question catalogue — rules planner on synthetic Monza session."""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from typing import Any, Callable, Optional

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_ENGINEER_V2_RULES_FAST", "1")

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests.test_engineer_v2_tools_race import _synthetic_20_car  # noqa: E402
from tests.test_phase5_review_outcomes import PlanForPitToolTests  # noqa: E402
from telemetry.voice_talkback.context import build_context  # noqa: E402
from telemetry.voice_talkback.understand import understand  # noqa: E402
from telemetry.voice_talkback.query import answer_text  # noqa: E402
from telemetry.voice_talkback.conversation_gate import evaluate_transcript_gate, reset_gate_state  # noqa: E402

_RAW_CODE = re.compile(
    r"\b(pit_lap_not_in_future|no_legal_plan_at_pit_lap|UNKNOWN_INTENT|_ACK)\b",
    re.I,
)
_HONEST_UNAVAILABLE = re.compile(
    r"\b(not current|not available|no reliable|stand by|didn't catch|no damage|no figure|no lap)\b",
    re.I,
)


@dataclass
class Case:
    question: str
    intent: str
    tool: str | None = None
    fragment: str | None = None
    car: str | None = None
    check: Callable[[dict[str, Any]], bool] | None = None


def _default_check(row: dict[str, Any], c: Case) -> bool:
    if row["intent"] != c.intent:
        return False
    text = row["text"]
    if _RAW_CODE.search(text):
        return False
    if "None" in text:
        return False
    if c.fragment and c.fragment.lower() not in text.lower():
        return False
    if c.car and c.car.lower() not in text.lower():
        return False
    text = row["text"]
    if c.tool and c.tool not in (row.get("tool_called") or ""):
        if not _HONEST_UNAVAILABLE.search(text):
            return False
    return True


CASES: list[Case] = [
    Case("radio check", "RADIO_CHECK", fragment="Loud and clear"),
    Case("can you hear me", "RADIO_CHECK", fragment="Loud and clear"),
    Case("do you copy", "RADIO_CHECK", fragment="Loud and clear"),
    Case("mi senti", "RADIO_CHECK", fragment="Loud and clear"),
    Case("previous lap time", "PLAYER_LAP_HISTORY", "get_player_lap_history", "last lap"),
    Case("compare last lap to the two before", "PLAYER_LAP_HISTORY", "get_player_lap_history", "lap before"),
    Case("what's my best lap", "PLAYER_LAP_HISTORY", fragment="best"),
    Case("target lap", "TARGET_LAP_TIME", "get_target_lap_time", "catch"),
    Case("gap to the leader", "GAP_LEADER", "get_gap", "leader"),
    Case("gap ahead", "GAP_AHEAD", fragment="ahead"),
    Case("gap with Lance Stroll", "GAP_TARGET", "get_gap", car="Stroll"),
    Case("gap to P8", "GAP_TARGET", fragment="P8"),
    Case("gap to car 11", "GAP_TARGET", fragment="11"),
    Case("am I gaining", "GAP_TREND", fragment="gain"),
    Case("car ahead last lap", "LAP_TIME_AHEAD", fragment="lap"),
    Case("where is Verstappen", "DRIVER_LOOKUP", "get_driver", car="Verstappen"),
    Case("did Verstappen change wing", "DRIVER_LOOKUP", fragment="Verstappen"),
    Case("how long was Verstappen's stop", "DRIVER_LOOKUP", car="Verstappen"),
    Case("what's our position", "CURRENT_POSITION", fragment="P"),
    Case("what strategy", "CURRENT_STRATEGY", fragment="plan"),
    Case("full plan", "CURRENT_STRATEGY", fragment="plan"),
    Case("which lap are we pitting", "PIT_WINDOW", fragment="window"),
    Case("pit again or not", "CURRENT_STRATEGY", fragment="stop"),
    Case("tell me about the stop", "CURRENT_STRATEGY", fragment="plan"),
    Case("If I pit now which position will I end up", "PIT_REJOIN", "evaluate_rejoin", "rejoin"),
    Case("undercut", "UNDERCUT_OPPORTUNITY"),
    Case("overcut", "OVERCUT_OPPORTUNITY"),
    Case("wear rear-left", "TYRE_STATUS", fragment="wear"),
    Case("how long on these tyres", "TYRE_LIFE"),
    Case("laps on hards", "TYRE_STATUS"),
    Case("any damage", "DAMAGE_STATUS"),
    Case("wing feels fine I continue", "DAMAGE_STATUS", fragment="damage"),
    Case("fuel margin", "FUEL_STATUS", fragment="fuel"),
    Case("why yellow flag", "RACE_CONTROL"),
    Case("weather forecast", "CURRENT_WEATHER"),
    Case("full race update", "FULL_UPDATE"),
    Case("I want to pit on lap 20", "DRIVER_PIT_INTENT", "plan_for_pit", "20"),
    Case("I want mediums", "DRIVER_PIT_INTENT", "plan_for_pit"),
    Case("I'm coming in", "DRIVER_PIT_INTENT", "plan_for_pit"),
    Case("metto le medie", "DRIVER_PIT_INTENT", "plan_for_pit"),
    Case("which tyre now", "TYRE_CHOICE_NOW", "plan_for_pit", "Best"),
    Case("voglio le dure", "DRIVER_PIT_INTENT", "plan_for_pit"),
    Case("distacco con Stroll", "GAP_TARGET", "get_gap", car="Stroll"),
    Case("car slides on exit", "PIT_PROPOSAL"),
    Case("pit?", "SHOULD_BOX"),
    Case("fuel?", "FUEL_STATUS"),
    Case("box?", "SHOULD_BOX"),
    Case("", "TRANSCRIPT_GATE", check=lambda r: r["text"] is not None),
    Case(
        "Box, pit, undercut overcut tyres compound",
        "TRANSCRIPT_GATE",
        check=lambda r: r["text"] is not None,
    ),
]


def _tool_hint(ans_sources: list[str], expect: str | None) -> str:
    if not expect:
        return ",".join(ans_sources)
    if expect in ans_sources:
        return expect
    if expect == "plan_for_pit" and "plan_for_pit" in ans_sources:
        return "plan_for_pit"
    return ",".join(ans_sources)


def main() -> int:
    reset_gate_state()
    plan_brief = PlanForPitToolTests()._live_brief()
    telem, brief = _synthetic_20_car(player_pos=12)
    brief = {**brief, **plan_brief}
    idx = telem.get("player_car_index", 0)
    hist = {
        idx: {
            "laps": [
                {"lap_number": 8, "lap_time_ms": 83120},
                {"lap_number": 9, "lap_time_ms": 82950},
                {"lap_number": 10, "lap_time_ms": 82100},
            ]
        }
    }
    telem["session_history_by_car"] = hist
    for row in telem["participants"]:
        if row.get("race_number") == 18:
            row["name"] = "Lance Stroll"
        if row.get("vehicle_idx") == 1:
            row["name"] = "Max Verstappen"
    ctx = build_context(telem, brief)
    rows: list[dict[str, Any]] = []
    for case in CASES:
        if case.intent == "TRANSCRIPT_GATE":
            reset_gate_state()
            line = evaluate_transcript_gate(case.question)
            row = {
                "question": case.question or "(empty)",
                "intent": "TRANSCRIPT_GATE",
                "text": line,
                "tool_called": "",
                "ok": line is not None,
            }
            if case.check:
                row["ok"] = case.check(row)
            rows.append(row)
            continue
        u = understand(case.question)
        try:
            ans = answer_text(case.question, ctx)
            text = ans.text
            sources = list(ans.sources)
        except Exception as exc:
            text = f"ERR:{type(exc).__name__}"
            sources = []
        tool_called = _tool_hint(sources, case.tool)
        row = {
            "question": case.question,
            "intent": u.intent,
            "expect_intent": case.intent,
            "text": text[:160],
            "tool_called": tool_called,
        }
        row["ok"] = case.check(row) if case.check else _default_check(row, case)
        rows.append(row)
    print("| question | intent | ok | tool | fragment |")
    print("|---|---|:---:|:---:|---|")
    for row in rows:
        q = (row.get("question") or "")[:36].replace("|", "/")
        snippet = str(row.get("text") or "")[:48]
        print(f"| {q} | {row.get('intent')} | {row.get('ok')} | {row.get('tool_called','')} | {snippet} |")
    failed = sum(1 for r in rows if not r.get("ok"))
    summary = {"cases": len(rows), "failed": failed, "passed": len(rows) - failed}
    print(json.dumps(summary, ensure_ascii=True))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())