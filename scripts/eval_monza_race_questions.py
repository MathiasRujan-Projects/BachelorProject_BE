#!/usr/bin/env python3
"""Eval script for Monza 16 Nov question list (stdout JSON lines, no DB)."""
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
from telemetry.voice_talkback.context import build_context  # noqa: E402
from telemetry.voice_talkback.query import answer_text  # noqa: E402

QUESTIONS = [
    "gap to the leader",
    "lap time of the car ahead last lap",
    "where is Verstappen",
    "where is Leclerc",
    "gap with P8",
    "gap with Lance Stroll",
    "gap with car number 18",
    "am I gaining on the car ahead",
    "how much time have I gained on the car behind",
    "target lap",
    "did Verstappen change his wing",
    "If I pit now which position will I end up",
    "Should I pass the cars ahead or wait until they pit?",
]


def main() -> int:
    telem, brief = _synthetic_20_car(player_pos=12)
    for row in telem["participants"]:
        if row.get("race_number") == 18:
            row["name"] = "Lance Stroll"
    ctx = build_context(telem, brief)
    for q in QUESTIONS:
        ans = answer_text(q, ctx)
        print(json.dumps({"question": q, "intent": ans.intent, "text": ans.text, "sources": ans.sources}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())