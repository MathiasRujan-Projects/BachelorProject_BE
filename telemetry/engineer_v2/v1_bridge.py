"""Route residual V2 information questions to the grounded V1 answer path.

Runs synchronously with a short cap so the live turn still fits inside the
12 second budget and the 1.5 second holding acknowledgement is unchanged.
Phase 5 remains the only pit-call writer; answers are guarded before speech.
"""
from __future__ import annotations

import os
import threading
from typing import Any, Optional

from telemetry.engineer_v2.conversation import guard_phase5_text
from telemetry.engineer_v2.llm import UNKNOWN
from telemetry.engineer_v2.memory import CLASS_QUESTION

DEFAULT_BRIDGE_TIMEOUT_S = 2.0
_UNANSWERABLE = frozenset({"UNKNOWN_INTENT"})
_STAND_BY = (
    "stand by. say that again",
    "didn't catch a race question",
)


def bridge_timeout_s() -> float:
    """Wall-clock cap for one V1 bridge lookup (default 2.0 s)."""
    raw = (os.getenv("F1_ENGINEER_V2_V1_BRIDGE_TIMEOUT_S") or "").strip()
    if not raw:
        return DEFAULT_BRIDGE_TIMEOUT_S
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_BRIDGE_TIMEOUT_S
    if value <= 0:
        return DEFAULT_BRIDGE_TIMEOUT_S
    return value


def should_bridge(*, turn_class: str, intent: str) -> bool:
    """Only unknown V2 intents on a plain information question."""
    return intent == UNKNOWN and turn_class == CLASS_QUESTION


def _answerable(spoken: Any) -> bool:
    intent = str(spoken.intent or "")
    if intent in _UNANSWERABLE:
        return False
    text = " ".join(str(spoken.text or "").split()).lower()
    if not text:
        return False
    return not any(marker in text for marker in _STAND_BY)


def bridge_question(
    question: str,
    ctx: Any,
    facts: Any,
    *,
    timeout_s: Optional[float] = None,
) -> Optional[str]:
    """Return guarded V1 speech, or None when V1 cannot answer in time."""
    cap = bridge_timeout_s() if timeout_s is None else timeout_s
    holder: dict[str, Any] = {}

    def run() -> None:
        try:
            from telemetry.voice_talkback.query import answer_text
            from telemetry.voice_talkback.v2.orchestrator import guard_phase5_quote

            spoken = guard_phase5_quote(answer_text(question, ctx), ctx)
            holder["spoken"] = spoken
            holder["text"] = guard_phase5_text(spoken.text or "", facts)
        except Exception as exc:
            holder["error"] = exc

    worker = threading.Thread(target=run, name="engineer-v2-v1-bridge", daemon=True)
    worker.start()
    worker.join(cap)
    if worker.is_alive():
        return None
    if holder.get("error") is not None:
        return None
    spoken = holder.get("spoken")
    if spoken is None or not _answerable(spoken):
        return None
    text = str(holder.get("text") or "").strip()
    if not text or text.lower() in {"say again?", "say again."}:
        return None
    return text


__all__ = ["bridge_question", "bridge_timeout_s", "should_bridge"]