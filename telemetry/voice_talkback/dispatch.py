"""Choose V1 or V2 once per driver turn.

V1 is the existing grounded answer. V2 calls the same answer through its own
entry point. A failure inside V2 keeps that grounded answer and records why.

The version argument is the choice the service already read for this turn.
This module does not read it a second time when the caller passes it.

A reply built here is a requested talkback turn. It is not an automatic
engineer call: kind stays ``talkback``, the source is the driver input, and
the priority stays on the talkback band so a BOX or safety-car call (priority
40 from radio_delivery) is never overwritten by the answer.
"""
from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Any, Optional

from telemetry.voice_talkback.context import RaceContext
from telemetry.voice_talkback.query import Answer, answer_text
from telemetry.voice_talkback.understand import Understanding
from telemetry.voice_talkback.v2.contract import talkback_delivery
from telemetry.voice_talkback.versioning import load_conversation_version, normalize_version

logger = logging.getLogger("telemetry.voice_talkback.dispatch")

V1_ENTRY = "telemetry.voice_talkback.query.answer_text"

__all__ = ["V1_ENTRY", "answer_driver_request", "complete_offline_turn", "talkback_delivery"]


def answer_driver_request(
    question: str,
    ctx: RaceContext,
    previous: Optional[Understanding] = None,
    llm=None,
    *,
    version: Optional[str] = None,
    source: str = "typed",
    turn_id: Optional[str] = None,
) -> Answer:
    chosen = normalize_version(version) if version is not None else load_conversation_version()
    turn = turn_id or uuid.uuid4().hex
    if chosen == "v2":
        try:
            from telemetry.voice_talkback.v2.orchestrator import answer_v2

            return answer_v2(question, ctx, previous, llm, source=source, turn_id=turn)
        except Exception:
            logger.exception("v2 conversation failed; grounded answer kept")
            spoken = answer_text(question, ctx, previous, llm)
            return _attach(spoken, "v2", turn, source, "v2_error", ctx)
    spoken = answer_text(question, ctx, previous, llm)
    return _attach(spoken, "v1", turn, source, None, ctx)


def complete_offline_turn(
    question: str,
    ctx: RaceContext,
    previous: Optional[Understanding] = None,
    *,
    log_path: Optional[Path] = None,
) -> Answer:
    """Typed answer used when the voice process is not running."""
    spoken = answer_driver_request(question, ctx, previous=previous, source="typed")
    block = (spoken.details or {}).get("conversation") or {}
    from telemetry.voice_talkback.turn_log import append_turn

    append_turn(_log_payload(question, ctx, spoken, block), log_path)
    return spoken


def _attach(
    spoken: Answer,
    version: str,
    turn_id: str,
    source: str,
    fallback: Optional[str],
    ctx: Optional[RaceContext] = None,
) -> Answer:
    details = dict(spoken.details or {})
    block = dict(details.get("conversation") or {})
    delivery = talkback_delivery(
        source=source,
        turn_id=turn_id,
        text=spoken.text,
        session_uid=None if ctx is None else getattr(ctx, "session_uid", None),
        lap=None if ctx is None else getattr(ctx, "completed_lap", None),
    )
    block["version"] = version
    block["entry_point"] = V1_ENTRY
    block["turn_id"] = turn_id
    block["input_source"] = source
    block["grounded_sources"] = list(spoken.sources)
    block["fallback_reason"] = fallback
    block["delivery"] = {
        "kind": delivery["kind"],
        "source": delivery["source"],
        "priority": delivery["priority"],
        "event_id": delivery["event_id"],
        "radio_delivery_id": delivery["radio_delivery_id"],
        "solicited": True,
    }
    details["conversation"] = block
    spoken.details = details
    return spoken


def _log_payload(question: str, ctx: RaceContext, spoken: Answer, block: dict[str, Any]) -> dict[str, Any]:
    return {
        "conversation_version": block.get("version"),
        "session_uid": getattr(ctx, "session_uid", None),
        "turn_id": block.get("turn_id"),
        "input_source": block.get("input_source") or "typed",
        "recognized_text": question,
        "entry_point": block.get("entry_point"),
        "grounded_sources": block.get("grounded_sources") or list(spoken.sources),
        "driver": question,
        "text": spoken.text,
        "intent": spoken.intent,
        "sources": list(spoken.sources),
        "fallback_reason": block.get("fallback_reason"),
    }
