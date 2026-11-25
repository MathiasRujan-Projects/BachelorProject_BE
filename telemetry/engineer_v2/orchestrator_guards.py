"""Enforced post-LLM guards for the V2 tool orchestrator."""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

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

_STRATEGY_HINT = re.compile(
    r"\b("
    r"stay\s+out|"
    r"box(?:ing)?|"
    r"pit|"
    r"tyre|tire|"
    r"compound|"
    r"undercut|"
    r"overcut|"
    r"gap|"
    r"fuel|"
    r"window|"
    r"strategy|"
    r"position|"
    r"lap|"
    r"wear|"
    r"weather|"
    r"rain"
    r")\b",
    re.I,
)

_STRATEGY_REDIRECT = (
    "That's driving — I stick to strategy and race info. "
    "What do you need on tyres, gaps, or the plan?"
)

_WHATIF_TOOLS = frozenset({"evaluate_stop_counterfactual", "plan_for_pit"})
_HYPOTHETICAL_ONLY = frozenset({"evaluate_stop_counterfactual", "plan_for_pit", "strategy_alternatives"})
_IMPERATIVE_PIT = re.compile(
    r"\b(?:box(?:ing)?\s+this\s+lap|come\s+in(?:\s+now)?|pit\s+this\s+lap|rientra)\b",
    re.I,
)


def _tidy_after_strip(text: str) -> str:
    out = re.sub(r"\s+([.!?,;:])", r"\1", text)
    out = re.sub(r"^[,\s]+", "", out)
    out = re.sub(r"\s+and\s+and\b", " and", out, flags=re.I)
    return " ".join(out.split())


def guard_strategy_only(text: str) -> str:
    """Remove driving-coaching phrases; keep pit/strategy content."""
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return cleaned
    if not _COACHING.search(cleaned):
        return cleaned
    stripped = _COACHING.sub(" ", cleaned)
    stripped = _tidy_after_strip(stripped)
    if stripped and _STRATEGY_HINT.search(stripped):
        return stripped
    if not stripped:
        return _STRATEGY_REDIRECT
    return _STRATEGY_REDIRECT


def tool_rows_include_hypothetical(tool_rows: Sequence[Mapping[str, Any]]) -> bool:
    for row in tool_rows:
        name = str(row.get("name") or "")
        if name not in _HYPOTHETICAL_ONLY:
            continue
        result = row.get("result") if isinstance(row.get("result"), dict) else {}
        kind = str(result.get("data_kind") or "")
        if kind in ("hypothetical", "predicted") or name in _WHATIF_TOOLS:
            return True
    return False


def phase5_says_box(facts: RaceFacts) -> bool:
    return bool(facts.decision_fresh and str(facts.action or "").strip().upper() == "BOX")


def guard_whatif_no_pit_order(
    text: str,
    tool_rows: Sequence[Mapping[str, Any]],
    facts: RaceFacts,
) -> str:
    """Block imperative pit wording from what-if-only evidence unless Phase 5 says BOX."""
    if phase5_says_box(facts):
        return text
    if not tool_rows_include_hypothetical(tool_rows):
        return text
    operational = any(
        str(row.get("name") or "") in ("operational_strategy", "pit_window", "get_phase5_brief")
        and row.get("available")
        for row in tool_rows
    )
    if operational and facts.decision_fresh:
        return text
    if _IMPERATIVE_PIT.search(text):
        return "That's a what-if on the sim — the operational call is unchanged."
    return text


def apply_orchestrator_guards(
    text: str,
    facts: RaceFacts,
    tool_rows: Optional[Sequence[Mapping[str, Any]]] = None,
) -> str:
    """Phase 5 pit authority, what-if guard, and strategy-only scope."""
    from telemetry.engineer_v2.tool_fallback import scrub_engineer_internals

    raw = scrub_engineer_internals(text)
    scoped = guard_strategy_only(raw)
    scoped = guard_whatif_no_pit_order(scoped, tool_rows or (), facts)
    return guard_phase5_text(scoped, facts)


__all__ = [
    "apply_orchestrator_guards",
    "guard_strategy_only",
    "guard_whatif_no_pit_order",
    "phase5_says_box",
    "tool_rows_include_hypothetical",
]