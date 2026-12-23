"""Rules-only answers that skip the LLM tool orchestrator (Build 2.1 Block 4)."""
from __future__ import annotations

import re
from typing import Any, Optional

from telemetry.engineer_v2.conversation import guard_phase5_text
from telemetry.engineer_v2.contract import RaceFacts
from telemetry.voice_talkback.query import Answer, answer_text
from telemetry.voice_talkback.understand import Understanding, understand

SPOKEN_MAX_CHARS = 320

# Intents answered entirely via rules + grounded query (no OpenAI tool rounds).
RULES_FAST_INTENTS = frozenset(
    {
        "RADIO_CHECK",
        "REPEAT_LAST_MESSAGE",
        "GAP_LEADER",
        "GAP_TARGET",
        "GAP_AHEAD",
        "GAP_BEHIND",
        "GAP_TREND",
        "TARGET_LAP_TIME",
        "DRIVER_LOOKUP",
        "LAP_TIME_AHEAD",
        "OPPONENT_LAP",
        "CURRENT_POSITION",
        "PLAYER_PACE",
        "PLAYER_LAP_HISTORY",
        "DRIVER_PIT_INTENT",
        "TYRE_CHOICE_NOW",
        "PIT_REJOIN",
        "PIT_WINDOW",
        "CURRENT_STRATEGY",
        "STOP_COUNT",
        "UNDERCUT_OPPORTUNITY",
        "OVERCUT_OPPORTUNITY",
        "TYRE_STATUS",
        "DAMAGE_STATUS",
        "FUEL_STATUS",
        "CURRENT_WEATHER",
        "RAIN_BEFORE_PIT",
        "FULL_UPDATE",
        "OVERTAKE_STRATEGY",
        "RIVAL_LAP_DELTA",
        "FASTEST_LAP",
        "OPPONENT_LAP",
        "CURRENT_WEATHER",
        "NEXT_PLANNED_STOP",
        "TALK_CONTROL",
        "PIT_PLAN_CONFIRM",
        "PIT_PLAN_REJECT",
        "DRIVER_PLAN_REVERT",
        "WHY_STOPS",
        "STOP_COMPARE",
    }
)

_TARGET_LAP_TIME = re.compile(r"\b(target lap|tempo obiettivo)\b", re.I)


def clamp_spoken(text: str, *, limit: int = SPOKEN_MAX_CHARS) -> str:
    spoken = " ".join(str(text or "").split())
    if len(spoken) <= limit:
        return spoken
    from telemetry.engineer_v2.radio_sentence import _SENTENCE_BOUNDARY

    sentences = [s.strip() for s in _SENTENCE_BOUNDARY.split(spoken) if s.strip()]
    if not sentences:
        sentences = [spoken]
    kept: list[str] = []
    used = 0
    for sent in sentences:
        end = sent if sent[-1:] in ".!?" else f"{sent}."
        extra = len(end) + (1 if kept else 0)
        if used + extra <= limit:
            kept.append(end)
            used += extra
        else:
            break
    if kept:
        return " ".join(kept)
    cut = spoken[: limit - 3].rsplit(" ", 1)[0]
    if cut and cut[-1] not in ".!?":
        cut = f"{cut}."
    return cut


def is_rules_fast_intent(intent: str, question: str) -> bool:
    if intent == "PIT_PROPOSAL":
        folded = " ".join(str(question or "").split()).lower()
        if re.search(r"\b(two[- ]stop|one[- ]stop)\b", folded):
            return True
        return False
    if intent not in RULES_FAST_INTENTS:
        return False
    if intent == "PIT_WINDOW" and _TARGET_LAP_TIME.search(question):
        return False
    return True


def guard_fast_path_text(text: str, facts: RaceFacts) -> tuple[str, Optional[str]]:
    """Phase 5 guard on rules-fast answers (never invent BOX/STAY)."""
    cleaned = clamp_spoken(" ".join(str(text or "").split()))
    guarded = guard_phase5_text(cleaned, facts)
    if guarded != cleaned:
        return guarded, "phase5_text"
    return guarded, None


def try_rules_fast_answer(
    question: str,
    ctx: Any,
    *,
    previous: Optional[Understanding] = None,
    facts: Optional[RaceFacts] = None,
    dialogue: Any = None,
) -> Optional[Answer]:
    """Return a grounded rules answer when the understander is confident."""
    if previous is None and dialogue is not None and hasattr(dialogue, "previous_understanding"):
        previous = dialogue.previous_understanding()
    from telemetry.voice_talkback.proposal_pending import resolve_proposal_followup

    session_uid = getattr(ctx, "session_uid", None)
    followup = resolve_proposal_followup(
        question,
        session_uid,
        previous_intent=previous.intent if previous is not None else None,
    )
    if followup is not None:
        understood = Understanding(followup)
    else:
        understood = understand(question, previous)
    if not is_rules_fast_intent(understood.intent, question):
        return None
    if understood.intent == "DRIVER_PIT_INTENT" or understood.intent == "TYRE_CHOICE_NOW":
        from telemetry.voice_talkback.driver_intent import answer_driver_intent

        spoken = answer_driver_intent(ctx, question, understood)
    elif understood.intent == "PLAYER_LAP_HISTORY":
        from telemetry.voice_talkback.player_lap_speech import answer_player_lap_history

        spoken = answer_player_lap_history(ctx, question, understood)
    elif understood.intent == "RIVAL_LAP_DELTA":
        from telemetry.voice_talkback.player_lap_speech import answer_rival_lap_delta

        spoken = answer_rival_lap_delta(ctx, question, understood, dialogue=dialogue)
    else:
        spoken = answer_text(question, ctx, previous)
    spoken.text = clamp_spoken(spoken.text)
    spoken.details = {**spoken.details, "fast_path": True, "understanding": understood.__dict__}
    if facts is not None and understood.intent not in ("PIT_PLAN_CONFIRM", "PIT_PLAN_REJECT"):
        guarded, guard_reason = guard_fast_path_text(spoken.text, facts)
        spoken.text = guarded
        if guard_reason:
            spoken.details["phase5_guard"] = guard_reason
    return spoken