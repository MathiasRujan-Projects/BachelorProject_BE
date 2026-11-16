"""Driver-declared strategy plan: evaluated by Phase 5, shown on the brief overlay."""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from telemetry.strategy_sim import plan_text
from telemetry.voice_talkback.driver_intent import (
    answer_driver_intent,
    clear_driver_intent,
    latest_driver_intent,
    record_driver_intent,
)
from telemetry.voice_talkback.query import Answer
from telemetry.voice_talkback.understand import Understanding

_STORE: dict[str, dict[str, Any]] = {}


def record_active_driver_plan(session_uid: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    row = {
        **dict(payload),
        "trace_module": "build22_driver_plan_v1",
        "session_uid": str(session_uid),
    }
    _STORE[str(session_uid)] = row
    return row


def latest_driver_plan(session_uid: Any) -> Optional[dict[str, Any]]:
    return _STORE.get(str(session_uid or ""))


def clear_driver_plan(session_uid: Any) -> None:
    _STORE.pop(str(session_uid or ""), None)


def apply_plan_overlay(brief: dict[str, Any], session_uid: Any) -> dict[str, Any]:
    """Read-only dashboard overlay; does not change Phase 5 BOX/STAY OUT."""
    row = latest_driver_plan(session_uid)
    if not row:
        return brief
    out = dict(brief)
    strategy = dict(out.get("strategy") or {})
    spoken = row.get("plan_spoken") or row.get("plan_text")
    if isinstance(spoken, str) and spoken.strip():
        strategy = {**strategy, "driver_plan_overlay": spoken.strip(), "plan": spoken.strip()}
    pf = row.get("plan_for_pit")
    if isinstance(pf, dict) and isinstance(pf.get("plan"), dict):
        text = plan_text(pf["plan"])
        if text:
            strategy = {**strategy, "driver_plan_overlay": text, "plan": text}
    out["strategy"] = strategy
    return out


def answer_driver_plan_change(ctx: Any, question: str, understood: Understanding) -> Answer:
    """box on lap N / two stops / back to model plan."""
    intent = understood.intent
    session_uid = str(getattr(ctx, "session_uid", "") or "0")
    folded = question.lower()
    if intent == "DRIVER_PLAN_REVERT":
        clear_driver_plan(session_uid)
        clear_driver_intent(session_uid)
        return Answer(
            "Back on the model plan.",
            intent,
            ["phase5"],
            "informational",
        )
    if re.search(r"\btwo[- ]stops?\b", folded) and not understood.lap:
        understood = Understanding(
            "DRIVER_PIT_INTENT",
            two_stop=True,
            compound=understood.compound,
            lap=understood.lap,
        )
    ans = answer_driver_intent(ctx, question, understood)
    trace = {}
    if isinstance(ans.details, dict):
        trace = ans.details.get("driver_intent_trace") or {}
    pf = ans.details.get("plan_for_pit") if isinstance(ans.details, dict) else {}
    if not isinstance(pf, dict):
        pf = {}
    spoken = ans.details.get("plan_spoken") if isinstance(ans.details, dict) else None
    if not spoken and isinstance(pf.get("plan"), dict):
        spoken = plan_text(pf["plan"])
    active = record_active_driver_plan(
        session_uid,
        {
            "question": question,
            "plan_for_pit": pf,
            "plan_spoken": spoken,
            "trace": trace,
        },
    )
    details = dict(ans.details or {})
    details["driver_plan_trace"] = active
    return Answer(ans.text, intent, list(ans.sources), ans.authority, details=details)