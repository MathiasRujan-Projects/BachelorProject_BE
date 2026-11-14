"""Read-only HTTP helper for POST /engineer/ask.

The handler reads telemetry and the Phase 5 brief. It does not append a
driver note, write the brief, or publish radio.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.conversation import ask
from telemetry.engineer_v2.snapshot import build_from_live


def answer_live(
    question: str,
    telemetry: Optional[Mapping[str, Any]] = None,
    brief: Optional[Mapping[str, Any]] = None,
    radio: Optional[Any] = None,
    *,
    now: Optional[datetime] = None,
    shadow: Optional[Mapping[str, Any]] = None,
    prerace: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    snapshot = build_from_live(
        telemetry,
        brief,
        radio,
        now=now,
        shadow=shadow,
        prerace=prerace,
    )
    reply = ask(question, snapshot)
    body = reply.public()
    body["driver"] = " ".join(str(question or "").split())
    body["origin"] = snapshot.origin
    body["label"] = snapshot.label
    body["utterance"] = {
        "priority": reply.utterance_priority,
        "topic": reply.topic,
        "text": reply.text,
    }
    return body
