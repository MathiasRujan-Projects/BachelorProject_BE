"""Contextual holding-ack line selection by question type."""
from __future__ import annotations

import re
from typing import Optional, Sequence

from telemetry.phase9_radio import HOLDING_ACK_IDS

_GAP = re.compile(
    r"\b(gap|distanza|distacco|ahead|behind|davanti|dietro|leader|rival|"
    r"verstappen|stroll|p\d{1,2}\b|car\s+(ahead|behind)|position|who is)\b",
    re.I,
)
_WEATHER = re.compile(
    r"\b(weather|rain|raining|forecast|pioggia|wet|intermediate|wets?|"
    r"umbrella|training)\b",
    re.I,
)
_STRATEGY = re.compile(
    r"\b(tyre|tire|compound|pit|box|stop|stint|undercut|overcut|fuel|ers|"
    r"strategy|plan|window|medium|soft|hard|mescol|gomm|usura)\b",
    re.I,
)

_CATEGORY_POOLS: dict[str, tuple[str, ...]] = {
    "gap": (
        "PHASE9_ACK_GAP_001",
        "PHASE9_ACK_GAP_002",
    ),
    "weather": (
        "PHASE9_ACK_WEATHER_001",
        "PHASE9_ACK_WEATHER_002",
    ),
    "strategy": (
        "PHASE9_ACK_STRAT_001",
        "PHASE9_ACK_STRAT_002",
    ),
    "generic": HOLDING_ACK_IDS,
}


def holding_ack_category(question: str, intent: Optional[str] = None) -> str:
    text = str(question or "")
    if intent:
        upper = intent.upper()
        if upper in {"WEATHER_FORECAST", "RAIN_ETA", "CURRENT_WEATHER", "WET_TYRE_CHOICE"}:
            return "weather"
        if upper.startswith("GAP_") or upper in {
            "CAR_BEHIND",
            "CAR_AHEAD",
            "RIVAL_INFO",
            "OTHER_DRIVER",
            "DRIVER_LOOKUP",
            "RIVAL_LAP_DELTA",
            "POSITION",
            "PACE_BEHIND",
            "PACE_AHEAD",
        }:
            return "gap"
        if upper in {
            "TYRE_STATUS",
            "EXTEND_STINT",
            "SHOULD_BOX",
            "FUEL",
            "FULL_UPDATE",
            "PIT_WINDOW",
            "UNDERCUT_OPPORTUNITY",
            "OVERCUT_OPPORTUNITY",
        }:
            return "strategy"
    if _WEATHER.search(text):
        return "weather"
    if _GAP.search(text):
        return "gap"
    if _STRATEGY.search(text):
        return "strategy"
    return "generic"


def holding_ack_pool(category: str) -> tuple[str, ...]:
    """Ordered clip ids to try; generic acks are always the fallback tail."""
    primary = _CATEGORY_POOLS.get(category) or _CATEGORY_POOLS["generic"]
    if category == "generic":
        return primary
    return primary + HOLDING_ACK_IDS


def pick_from_pool(available: Sequence[str], pool: Sequence[str]) -> Optional[str]:
    from telemetry.engineer_v2.holding_ack_rotation import pick_holding_ack_id

    ordered = [clip_id for clip_id in pool if clip_id in available]
    if not ordered:
        return pick_holding_ack_id(available)
    if len(ordered) == 1:
        return ordered[0]
    return pick_holding_ack_id(ordered)


__all__ = ["holding_ack_category", "holding_ack_pool", "pick_from_pool"]