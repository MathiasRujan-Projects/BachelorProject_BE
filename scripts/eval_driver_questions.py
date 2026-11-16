#!/usr/bin/env python3
"""Mathias question catalogue — rules planner on synthetic Monza session (stdout table)."""
from __future__ import annotations

import json
import os
import sys

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests.test_engineer_v2_tools_race import _synthetic_20_car  # noqa: E402
from tests.test_phase5_review_outcomes import PlanForPitToolTests  # noqa: E402
from telemetry.voice_talkback.context import build_context  # noqa: E402
from telemetry.voice_talkback.understand import understand  # noqa: E402
from telemetry.voice_talkback.query import answer_text  # noqa: E402
from telemetry.voice_talkback.fast_path import is_rules_fast_intent  # noqa: E402
from telemetry.voice_talkback.conversation_gate import evaluate_transcript_gate  # noqa: E402

CASES: list[tuple[str, str, str | None]] = [
    ("radio check", "RADIO_CHECK", None),
    ("can you hear me", "RADIO_CHECK", None),
    ("do you copy", "RADIO_CHECK", None),
    ("mi senti", "RADIO_CHECK", None),
    ("previous lap time", "PLAYER_LAP_HISTORY", "get_player_lap_history"),
    ("target lap", "TARGET_LAP_TIME", "get_target_lap_time"),
    ("gap to the leader", "GAP_LEADER", "get_gap"),
    ("gap ahead", "GAP_AHEAD", None),
    ("gap with Lance Stroll", "GAP_TARGET", "get_gap"),
    ("where is Verstappen", "DRIVER_LOOKUP", "get_driver"),
    ("what's our pit window", "PIT_WINDOW", None),
    ("which lap are we pitting", "PIT_WINDOW", None),
    ("If I pit now which position will I end up", "PIT_REJOIN", "evaluate_rejoin"),
    ("I want to pit next lap which tyre", "DRIVER_PIT_INTENT", "plan_for_pit"),
    ("which tyre now", "TYRE_CHOICE_NOW", "plan_for_pit"),
    ("voglio fermarmi al prossimo giro, che gomma metto?", "DRIVER_PIT_INTENT", "plan_for_pit"),
    ("distacco con Stroll", "GAP_TARGET", "get_gap"),
    ("tempo giro precedente", "PLAYER_LAP_HISTORY", "get_player_lap_history"),
    ("", "TRANSCRIPT_GATE", None),
    ("Box, pit, undercut overcut tyres compound", "TRANSCRIPT_GATE", None),
]


def main() -> int:
    plan_brief = PlanForPitToolTests()._live_brief()
    telem, brief = _synthetic_20_car(player_pos=12)
    brief = {**brief, **plan_brief}
    for row in telem["participants"]:
        if row.get("race_number") == 18:
            row["name"] = "Lance Stroll"
        if row.get("vehicle_idx") == 1:
            row["name"] = "Max Verstappen"
    ctx = build_context(telem, brief)
    rows = []
    for question, expect_intent, expect_tool in CASES:
        if expect_intent == "TRANSCRIPT_GATE" and (
            not question.strip() or evaluate_transcript_gate(question) is not None
        ):
            line = evaluate_transcript_gate(question)
            rows.append(
                {
                    "question": question or "(empty)",
                    "intent": "TRANSCRIPT_GATE",
                    "expect_intent": expect_intent,
                    "ok_intent": line is not None,
                    "fast_path": False,
                    "tool_hint": expect_tool,
                    "text": (line or "")[:120],
                }
            )
            continue
        u = understand(question)
        try:
            ans = answer_text(question, ctx)
            ans_text = ans.text
        except Exception as exc:
            ans_text = f"ERR:{type(exc).__name__}"
        fast = is_rules_fast_intent(u.intent, question)
        ok = u.intent == expect_intent
        rows.append(
            {
                "question": question,
                "intent": u.intent,
                "expect_intent": expect_intent,
                "ok_intent": ok,
                "fast_path": fast,
                "tool_hint": expect_tool,
                "text": ans_text[:120],
            }
        )
    print("| question | intent | ok | fast | tool | text |")
    print("|---|---|:---:|:---:|---|---|")
    for row in rows:
        q = (row["question"] or "")[:40].replace("|", "/")
        print(
            f"| {q} | {row['intent']} | {row['ok_intent']} | {row['fast_path']} | {row.get('tool_hint') or ''} | {row['text'][:60]} |"
        )
    failed = sum(1 for r in rows if not r.get("ok_intent"))
    print(json.dumps({"cases": len(rows), "failed": failed}, ensure_ascii=True))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())