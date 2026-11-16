"""Driver handling / car feedback log (read-only; no strategy writes)."""
from __future__ import annotations

from typing import Any

_LOG: list[dict[str, Any]] = []


def log_driver_feedback(session_uid: Any, question: str, *, topic: str = "handling") -> dict[str, Any]:
    row = {"session_uid": str(session_uid or ""), "question": question, "topic": topic}
    _LOG.append(row)
    if len(_LOG) > 200:
        del _LOG[:100]
    return row


def recent_feedback(session_uid: Any) -> list[dict[str, Any]]:
    key = str(session_uid or "")
    return [row for row in _LOG if row.get("session_uid") == key][-5:]


def reset_feedback_log() -> None:
    _LOG.clear()