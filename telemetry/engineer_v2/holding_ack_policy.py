"""When to arm a holding acknowledgement before orchestration."""
from __future__ import annotations

import os
from typing import Any, Optional

from telemetry.engineer_v2.request_slots import extract_request_slots


def _rules_fast_enabled() -> bool:
    return (os.getenv("F1_ENGINEER_V2_RULES_FAST") or "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def should_arm_holding_ack(
    question: str,
    *,
    facts: Any = None,
    session_uid: Optional[str] = None,
) -> bool:
    """Skip ack when the answer is expected to be ready before the delay threshold."""
    from telemetry.voice_talkback.conversation_gate import evaluate_transcript_gate

    gate = evaluate_transcript_gate(
        question,
        session_uid=session_uid,
        live_lap=None,
    )
    if gate is not None:
        return False
    if len(extract_request_slots(question)) > 1:
        return True
    if _rules_fast_enabled():
        from telemetry.voice_talkback.fast_path import is_rules_fast_intent
        from telemetry.voice_talkback.understand import understand

        understood = understand(question)
        if is_rules_fast_intent(understood.intent, question):
            return False
    return True


__all__ = ["should_arm_holding_ack"]