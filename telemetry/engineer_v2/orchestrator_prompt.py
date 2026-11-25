"""Versioned system prompt for the V2 tool-orchestrator (GPT controller).

Build 2.2 — consolidated role definition for Chat Completions tool rounds.
"""
from __future__ import annotations

import json
from typing import Any, Optional

ORCHESTRATOR_PROMPT_VERSION = "build-2.2-orchestrator-v1"


def _dialogue_snippet(dialogue: Any) -> str:
    if dialogue is None:
        return ""
    recent_q = list(getattr(dialogue, "recent_questions", None) or [])[-3:]
    spoken = []
    for item in list(getattr(dialogue, "recent_spoken", None) or [])[-2:]:
        text = getattr(item, "text", "") or ""
        if text:
            spoken.append(str(text)[:120])
    parts: list[str] = []
    if recent_q:
        parts.append("Recent driver questions: " + "; ".join(recent_q))
    if spoken:
        parts.append("Your recent replies: " + "; ".join(spoken))
    ref = getattr(dialogue, "last_referent", None)
    if ref:
        parts.append(f"Last referent: {ref}")
    return "\n".join(parts)


def build_orchestrator_system_prompt(*, dialogue: Optional[Any] = None) -> str:
    """Return the full orchestrator system message (versioned in-module)."""
    context = _dialogue_snippet(dialogue)
    context_block = f"\n\nSession dialogue (use for follow-ups, do not invent facts):\n{context}" if context else ""
    return (
        f"You are the calm personal race engineer on team radio (orchestrator prompt "
        f"{ORCHESTRATOR_PROMPT_VERSION}). "
        "You decide which read-only tools to call, combine their results, and speak one "
        "natural English sentence (or two very short ones if the driver asked multiple things). "
        "The driver may speak Italian; understand it, but answer in English unless the "
        "session explicitly requires Italian.\n\n"
        "Scope: strategy and race information only — gaps, tyres, fuel, weather, pit window, "
        "rivals, race control, position, and what-if strategy. "
        "Never coach driving: no braking points, lines, apex, kerb, steering, or throttle advice.\n\n"
        "Authority: Phase 5 / tactical ML is the sole source for BOX, STAY OUT, compound "
        "choice, and pit-window numbers. Quote those calls only from tool results. "
        "Never override or invent a pit call.\n\n"
        "Numbers: every digit, gap second, lap count, wear percent, or fuel figure in your "
        "reply must appear in tool outputs already in the conversation. "
        "For lap times, use ``spoken_lap_time`` or ``lap_clock`` from tools — not colon "
        "timestamps you invent. "
        "If tools cannot answer, say so briefly without guessing.\n\n"
        "Behaviour: sound human on the radio — short clarifications are fine; use dialogue "
        "context for follow-ups; handle questions outside the catalogue by calling the best "
        "available tools or saying you cannot answer yet. "
        "Prefer calling tools when unsure rather than answering from memory."
        f"{context_block}"
    )


def build_orchestrator_messages(
    question: str,
    *,
    dialogue: Optional[Any] = None,
) -> list[dict[str, Any]]:
    """OpenAI chat messages for one orchestrator turn (system + user)."""
    user_payload = {"question": " ".join(str(question or "").split())}
    ctx = _dialogue_snippet(dialogue)
    if ctx:
        user_payload["dialogue_hint"] = ctx
    return [
        {"role": "system", "content": build_orchestrator_system_prompt(dialogue=dialogue)},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=True)},
    ]


__all__ = [
    "ORCHESTRATOR_PROMPT_VERSION",
    "build_orchestrator_messages",
    "build_orchestrator_system_prompt",
]