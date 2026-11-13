"""V2 entry point.

The sentence is the existing grounded answer. Tool reports are attached for
later reasoning and are not spoken on their own.
"""
from __future__ import annotations

from typing import Optional

from telemetry.voice_talkback.context import RaceContext
from telemetry.voice_talkback.query import Answer, answer_text
from telemetry.voice_talkback.understand import Understanding
from telemetry.voice_talkback.v2.contract import DriverRequest
from telemetry.voice_talkback.v2.tools import collect_tools

ENTRY_POINT = "telemetry.voice_talkback.v2.orchestrator.answer_v2"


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
    spoken = answer_text(question, ctx, previous, llm)
    details = dict(spoken.details or {})
    details["conversation"] = {
        "version": "v2",
        "entry_point": ENTRY_POINT,
        "turn_id": turn_id,
        "input_source": source,
        "grounded_sources": list(spoken.sources),
        "fallback_reason": None,
        "tool_error": tool_error,
    }
    details["v2_request"] = request.public()
    details["v2_tools"] = [item.public() for item in reports]
    spoken.details = details
    return spoken
