"""Intent and question hints for read-only tool prefetch (latency only; not a whitelist)."""
from __future__ import annotations

import re
from typing import Sequence

from telemetry.engineer_v2.race_prefetch import filtered_prefetch_names

from telemetry.engineer_v2.llm import (
    CAR_AHEAD,
    CAR_BEHIND,
    EXTEND_STINT,
    FUEL,
    GAP_AHEAD,
    GAP_BEHIND,
    PACE,
    PACE_AHEAD,
    PACE_BEHIND,
    SHOULD_BOX,
    TYRE_STATUS,
    UNKNOWN,
    WEATHER,
)

_INTENT_FIRST_TOOLS: dict[str, tuple[str, ...]] = {
    SHOULD_BOX: ("operational_strategy", "pit_window", "strategy_alternatives"),
    EXTEND_STINT: ("tyre_state", "degradation_estimate", "forecast_outlook"),
    TYRE_STATUS: ("tyre_state", "degradation_estimate", "forecast_outlook"),
    GAP_BEHIND: ("relevant_telemetry", "opponent_recent_laps", "player_recent_laps"),
    GAP_AHEAD: ("relevant_telemetry", "opponent_recent_laps", "player_recent_laps"),
    CAR_BEHIND: ("opponent_recent_laps", "relevant_telemetry"),
    CAR_AHEAD: ("opponent_recent_laps", "relevant_telemetry"),
    PACE: ("relevant_telemetry", "opponent_recent_laps", "player_recent_laps"),
    PACE_BEHIND: ("opponent_recent_laps", "player_recent_laps", "relevant_telemetry"),
    PACE_AHEAD: ("opponent_recent_laps", "player_recent_laps", "relevant_telemetry"),
    FUEL: ("relevant_telemetry", "get_phase5_brief"),
    WEATHER: ("race_conditions", "weather_speech_bundle"),
    UNKNOWN: ("get_race_facts",),
    "GAP_LEADER": ("get_gap", "get_standings"),
    "GAP_TARGET": ("get_gap", "get_driver"),
    "DRIVER_LOOKUP": ("get_driver", "get_standings"),
    "RIVAL_INFO": ("get_driver", "opponent_recent_laps", "get_gap"),
    "OTHER_DRIVER": ("get_driver", "get_standings"),
    "OPPONENT_LAP": ("get_driver", "opponent_recent_laps"),
    "RIVAL_LAP_DELTA": ("compare_lap_times", "get_player_lap_history", "opponent_recent_laps"),
    "FASTEST_LAP": ("get_standings", "opponent_recent_laps"),
    "GAP_TREND": ("get_gap_trend", "get_gap"),
    "TARGET_LAP_TIME": ("get_target_lap_time", "get_gap"),
    "PIT_REJOIN": ("evaluate_rejoin",),
    "OVERTAKE_STRATEGY": ("evaluate_overtake_strategy", "get_standings"),
}

_GAP = re.compile(r"\bgap\b|\bdistanz|\bdistacco\b", re.I)
_GAP_AHEAD = re.compile(r"\b(ahead|in front|davanti)\b", re.I)
_GAP_BEHIND = re.compile(r"\b(behind|dietro)\b", re.I)
_TYRE = re.compile(
    r"\b(tyre|tire|gomm|compound|wear|usura|degrad)\b|"
    r"\b(soft|medium|hard|inter|wet|morbid|medi|dur)\b",
    re.I,
)
_OPPONENT = re.compile(r"\b(opponent|ahead car|car ahead|davanti|dietro)\b", re.I)
_TARGET_LAP = re.compile(r"\b(target lap|tempo obiettivo)\b", re.I)
_COMPOUND = re.compile(
    r"\bcompound|mescol|gomm|soft|medium|hard|inter|wet|morbid|medi|dur|c[0-6]\b",
    re.I,
)


def _dedupe(names: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for name in names:
        key = str(name)
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return tuple(out)


def question_hint_tools(question: str) -> tuple[str, ...]:
    q = " ".join(str(question or "").split())
    hints: list[str] = []
    if _GAP.search(q):
        hints.append("relevant_telemetry")
        if _GAP_AHEAD.search(q) or not _GAP_BEHIND.search(q):
            hints.append("opponent_recent_laps")
    if _TYRE.search(q):
        hints.extend(["tyre_state", "relevant_telemetry"])
    if _COMPOUND.search(q) and _OPPONENT.search(q):
        hints.append("opponent_recent_laps")
    if _TARGET_LAP.search(q):
        hints.append("get_target_lap_time")
    return _dedupe(hints)


def prefetch_tool_names(intent: str, question: str) -> tuple[str, ...]:
    """Suggested first tools for warm-cache / single-round answers."""
    names = list(_INTENT_FIRST_TOOLS.get(intent or UNKNOWN, _INTENT_FIRST_TOOLS[UNKNOWN]))
    for hint in question_hint_tools(question):
        if hint not in names:
            names.append(hint)
    return filtered_prefetch_names(intent or UNKNOWN, question, _dedupe(names))