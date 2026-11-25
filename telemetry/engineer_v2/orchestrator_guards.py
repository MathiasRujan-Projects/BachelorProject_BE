"""Enforced post-LLM guards for the V2 tool orchestrator."""
from __future__ import annotations

import re

from telemetry.engineer_v2.conversation import guard_phase5_text
from telemetry.engineer_v2.contract import RaceFacts

_COACHING = re.compile(
    r"\b("
    r"brake\s+(?:earlier|later|harder|softer)|"
    r"lift\s+off|"
    r"turn\s+in|"
    r"apex|"
    r"trail\s+brake|"
    r"smooth\s+the\s+steering|"
    r"push\s+harder|"
    r"back\s+off|"
    r"short\s+shift|"
    r"use\s+more\s+kerb|"
    r"take\s+it\s+wide|"
    r"driving\s+line|"
    r"through\s+the\s+corner|"
    r"on\s+the\s+throttle|"
    r"carry\s+more\s+speed"
    r")\b",
    re.I,
)

_STRATEGY_REDIRECT = (
    "That's driving — I stick to strategy and race info. "
    "What do you need on tyres, gaps, or the plan?"
)


def guard_strategy_only(text: str) -> str:
    """Drop corner/driving coaching; keep strategy speech."""
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return cleaned
    if _COACHING.search(cleaned):
        return _STRATEGY_REDIRECT
    return cleaned


def apply_orchestrator_guards(text: str, facts: RaceFacts) -> str:
    """Phase 5 pit authority + strategy-only scope."""
    from telemetry.engineer_v2.tool_fallback import scrub_engineer_internals

    raw = scrub_engineer_internals(text)
    scoped = guard_strategy_only(raw)
    return guard_phase5_text(scoped, facts)


__all__ = ["apply_orchestrator_guards", "guard_strategy_only"]