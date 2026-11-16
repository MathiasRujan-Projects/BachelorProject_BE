"""Spoken answers for own-lap history (rules path)."""
from __future__ import annotations

import re
from typing import Any, Optional

from telemetry.engineer_v2.tools_player_laps import player_lap_history
from telemetry.engineer_v2.tools_registry import ToolSession
from telemetry.voice_talkback.fast_path import clamp_spoken
from telemetry.engineer_v2.tools_race import build_race_field, resolve_driver
from telemetry.voice_talkback.query import Answer, speak_lap_time
from telemetry.voice_talkback.understand import Understanding


def _telemetry(ctx: Any) -> dict:
    snap = getattr(ctx, "telemetry_snapshot", None)
    return dict(snap) if isinstance(snap, dict) else {}


def _brief(ctx: Any) -> dict:
    raw = getattr(ctx, "brief_snapshot", None) or getattr(ctx, "brief", None)
    return dict(raw) if isinstance(raw, dict) else {}


def answer_rival_lap_delta(ctx: Any, question: str, understood: Understanding) -> Answer:
    session = ToolSession(snapshot=_telemetry(ctx), brief=_brief(ctx), question=question)
    report = player_lap_history(session, {"mode": "last", "count": 1})
    field = build_race_field(_telemetry(ctx), _brief(ctx))
    behind, kind, _ = resolve_driver(question, field, to="behind")
    if behind is None or kind in ("missing", "ambiguous", "team_ambiguous"):
        return Answer(
            "I don't have the car behind's last lap yet.",
            "RIVAL_LAP_DELTA",
            ["missing"],
            "unavailable",
        )
    player_ms = None
    if report.available:
        laps = (report.result or {}).get("laps") or []
        if laps:
            player_ms = laps[-1].get("lap_time_ms")
    opp_ms = behind.get("last_lap_time_ms")
    if not isinstance(player_ms, int) or not isinstance(opp_ms, int):
        return Answer(
            "Not enough data on the last laps yet.",
            "RIVAL_LAP_DELTA",
            ["missing"],
            "unavailable",
        )
    delta = (player_ms - opp_ms) / 1000.0
    who = behind.get("name") or "the car behind"
    if abs(delta) < 0.05:
        text = f"Your last lap matched {who}, {speak_lap_time(player_ms)}."
    elif delta < 0:
        text = (
            f"Your last lap was {speak_lap_time(player_ms)}, "
            f"about {abs(delta):.1f} seconds faster than {who}."
        )
    else:
        text = (
            f"Your last lap was {speak_lap_time(player_ms)}, "
            f"about {delta:.1f} seconds slower than {who}."
        )
    return Answer(
        clamp_spoken(text),
        "RIVAL_LAP_DELTA",
        ["live_udp", "get_player_lap_history", "get_driver"],
        "informational",
    )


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
                f"{abs(delta) / 1000:.1f}s {'faster' if delta < 0 else 'slower'} than {label}"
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