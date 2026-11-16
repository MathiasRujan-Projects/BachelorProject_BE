"""Spoken answers for own-lap history (rules path)."""
from __future__ import annotations

import re
from typing import Any, Optional

from telemetry.engineer_v2.tools_player_laps import player_lap_history
from telemetry.engineer_v2.tools_registry import ToolSession
from telemetry.voice_talkback.fast_path import clamp_spoken
from telemetry.voice_talkback.query import Answer, speak_lap_time
from telemetry.voice_talkback.understand import Understanding


def answer_player_lap_history(ctx: Any, question: str, understood: Understanding) -> Answer:
    telem = getattr(ctx, "telemetry_snapshot", None) or {}
    snap = getattr(ctx, "brief_snapshot", None)
    if isinstance(snap, dict) and snap:
        brief = dict(snap)
    else:
        raw = getattr(ctx, "brief", None)
        brief = dict(raw) if isinstance(raw, dict) else {}
    session = ToolSession(snapshot=dict(telem), brief=brief, question=question)
    mode = "last"
    count = 3
    folded = question.lower()
    if re.search(r"\bcompare\b", folded) and re.search(r"\b(two|2)\s+before\b", folded):
        mode = "compare_last_three"
        count = 3
    elif re.search(r"\b(previous|last)\b", folded) and "lap" in folded:
        mode = "last"
        count = 1
    elif re.search(r"\bbest\b", folded):
        mode = "best"
    report = player_lap_history(session, {"mode": mode, "count": count})
    if not report.available:
        return Answer("No lap times for you yet.", "PLAYER_LAP_HISTORY", ["missing"], "unavailable")
    res = report.result or {}
    laps = res.get("laps") or []
    if mode == "best" and laps:
        best = min(laps, key=lambda row: int(row.get("lap_time_ms") or 999999999))
        text = f"Your best lap is {speak_lap_time(int(best['lap_time_ms']))}."
        return Answer(
            clamp_spoken(text),
            "PLAYER_LAP_HISTORY",
            ["live_udp", "get_player_lap_history"],
            "informational",
            details=res,
        )
    if mode == "compare_last_three" and len(laps) >= 2:
        last = laps[-1]
        last_ms = int(last.get("lap_time_ms") or 0)
        compare_bits: list[str] = []
        labels = ((2, "lap before"), (3, "two laps ago"))
        for offset, label in labels:
            if len(laps) < offset:
                continue
            prev_ms = int(laps[-offset].get("lap_time_ms") or 0)
            delta = last_ms - prev_ms
            compare_bits.append(
                f"{abs(delta) / 1000:.1f}s {'faster' if delta < 0 else 'slower'} than the {label}"
            )
        text = f"Last lap {speak_lap_time(last_ms)}, " + ", ".join(compare_bits)
        return Answer(
            clamp_spoken(text),
            "PLAYER_LAP_HISTORY",
            ["live_udp", "get_player_lap_history"],
            "informational",
            details=res,
        )
    if laps:
        last = laps[-1]
        text = f"Your last lap was {speak_lap_time(int(last['lap_time_ms']))}."
        return Answer(
            clamp_spoken(text),
            "PLAYER_LAP_HISTORY",
            ["live_udp", "get_player_lap_history"],
            "informational",
            details=res,
        )
    return Answer("No lap times for you yet.", "PLAYER_LAP_HISTORY", ["missing"], "unavailable")