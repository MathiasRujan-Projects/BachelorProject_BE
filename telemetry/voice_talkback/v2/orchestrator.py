"""V2 entry point.

The sentence is the existing grounded answer. Tool reports are attached for
later reasoning and are not spoken on their own.

A driver turn reaches this function from the talkback service:

    PTT / typed text
        -> STT (voice only)
        -> understand
        -> dispatch (v1 or v2, chosen once)
        -> answer_v2
        -> grounded answer_text
        -> synth
        -> arbiter

Nothing in this module writes the race brief, calls the strategy search, or
emits a pit call of its own. Box and stay wording is kept only when it quotes
the current Phase 5 action. Phase 8 and Phase 10 stay advisory.
"""
from __future__ import annotations

import re
from typing import Optional

from telemetry.voice_talkback.context import RaceContext
from telemetry.voice_talkback.query import Answer, answer_text
from telemetry.voice_talkback.understand import Understanding
from telemetry.voice_talkback.v2.contract import NOT_A_PIT_CALL, DriverRequest, talkback_delivery
from telemetry.voice_talkback.v2.tools import collect_tools

ENTRY_POINT = "telemetry.voice_talkback.v2.orchestrator.answer_v2"

_BOX_LINE = re.compile(r"^(?:box\b|box, box)", re.I)
_STAY_LINE = re.compile(r"^(?:stay out\b|no stop needed\. stay out\b)", re.I)
_HELD_CALL = "No current pit call. I have not changed the plan."


def guard_phase5_quote(spoken: Answer, ctx: RaceContext) -> Answer:
    """Drop a pit instruction that is not the current Phase 5 action.

    A BOX clip and a sentence that starts with Box are kept only when the
    brief action is BOX. Stay-out wording is kept only for STAY_OUT. The
    strategy dict on the context is not modified.
    """
    action = getattr(ctx, "action", None)
    plan = []
    stripped = False
    for item in spoken.clip_plan or []:
        if not isinstance(item, dict):
            plan.append(item)
            continue
        message = str(item.get("message") or "")
        if message == "PIT_002" and action != "BOX":
            stripped = True
            continue
        if message == "PIT_003" and action != "STAY_OUT":
            stripped = True
            continue
        plan.append(item)
    spoken.clip_plan = plan or None
    text = spoken.text or ""
    invented = (_BOX_LINE.match(text) and action != "BOX") or (_STAY_LINE.match(text) and action != "STAY_OUT")
    if invented:
        spoken.text = _HELD_CALL
        spoken.authority = "unavailable"
        spoken.sources = ["phase5"]
        spoken.clip_plan = None
        stripped = True
    if stripped:
        details = dict(spoken.details or {})
        details["pit_guard"] = "stripped_unquoted_call"
        spoken.details = details
    return spoken


def _advisory(reports: list, ctx: RaceContext) -> dict:
    """Phase 8 and Phase 10 labels. Both stay non-operational."""
    by_name = {getattr(item, "name", ""): item for item in reports}
    shadow = by_name.get("shadow_strategy_evidence")
    prerace = by_name.get("prerace_strategy_snapshot")
    shadow_result = shadow.result if shadow is not None and isinstance(shadow.result, dict) else {}
    prerace_result = prerace.result if prerace is not None and isinstance(prerace.result, dict) else {}
    identity = prerace_result.get("identity")
    if not identity and prerace is not None:
        identity = prerace.source
    quoted = ctx.action if ctx.action in ("BOX", "STAY_OUT") else None
    return {
        "phase8": {
            "label": shadow_result.get("shadow_label") or NOT_A_PIT_CALL,
            "available": bool(shadow is not None and shadow.available),
            "state": None if shadow is None else shadow.source,
            "operational": False,
        },
        "phase10": {
            "operational_promoted": False,
            "bound_to_session": bool(prerace_result.get("bound_to_session")),
            "identity": identity,
            "available": bool(prerace is not None and prerace.available),
        },
        "pit_authority": "phase5",
        "writes_state": False,
        "quoted_action": quoted,
    }


def _fallback_reason(spoken: Answer, tool_error: Optional[str]) -> Optional[str]:
    if tool_error:
        return "tool_error"
    details = spoken.details or {}
    if details.get("pit_guard") == "stripped_unquoted_call":
        return "unquoted_pit_call"
    lifecycle = details.get("lifecycle") if isinstance(details.get("lifecycle"), dict) else {}
    phase = lifecycle.get("reason") or lifecycle.get("phase")
    if phase in ("pre_race_provisional", "no_live_session", "stale_shadow", "missing_snapshot"):
        return str(phase)
    if details.get("shadow_state") == "stale":
        return "stale_shadow"
    return None


def answer_v2(
    question: str,
    ctx: RaceContext,
    previous: Optional[Understanding] = None,
    llm=None,
    *,
    source: str = "typed",
    turn_id: str,
) -> Answer:
    request = DriverRequest(
        text=question,
        session_uid=getattr(ctx, "session_uid", None),
        source=source,
        turn_id=turn_id,
        previous_intent=None if previous is None else previous.intent,
    )
    tool_error = None
    try:
        reports = collect_tools(ctx)
    except Exception as exc:
        reports = []
        tool_error = type(exc).__name__
    spoken = guard_phase5_quote(answer_text(question, ctx, previous, llm), ctx)
    details = dict(spoken.details or {})
    reason = _fallback_reason(spoken, tool_error)
    delivery = talkback_delivery(
        source=source,
        turn_id=turn_id,
        text=spoken.text,
        session_uid=getattr(ctx, "session_uid", None),
        lap=getattr(ctx, "completed_lap", None),
    )
    details["conversation"] = {
        "version": "v2",
        "entry_point": ENTRY_POINT,
        "turn_id": turn_id,
        "input_source": source,
        "grounded_sources": list(spoken.sources),
        "fallback_reason": reason,
        "tool_error": tool_error,
        "delivery": {
            "kind": delivery["kind"],
            "source": delivery["source"],
            "priority": delivery["priority"],
            "event_id": delivery["event_id"],
            "radio_delivery_id": delivery["radio_delivery_id"],
            "solicited": True,
        },
    }
    details["advisory"] = _advisory(reports, ctx)
    details["v2_request"] = request.public()
    details["v2_tools"] = [item.public() for item in reports]
    spoken.details = details
    return spoken
