"""Rules-only answers that skip the LLM tool orchestrator (Build 2.1 Block 4)."""
from __future__ import annotations

import re
from typing import Any, Optional

from telemetry.voice_talkback.query import Answer, answer_text
from telemetry.voice_talkback.understand import Understanding, understand

SPOKEN_MAX_CHARS = 220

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
    }
)

_TARGET_LAP_TIME = re.compile(r"\b(target lap|tempo obiettivo)\b", re.I)


def clamp_spoken(text: str, *, limit: int = SPOKEN_MAX_CHARS) -> str:
    words = " ".join(str(text or "").split())
    if len(words) <= limit:
        return words
    cut = words[: limit - 3].rsplit(" ", 1)[0]
    return cut + "..."


def is_rules_fast_intent(intent: str, question: str) -> bool:
    if intent not in RULES_FAST_INTENTS:
        return False
    if intent == "PIT_PROPOSAL":
        return False
    if intent == "PIT_WINDOW" and _TARGET_LAP_TIME.search(question):
        return False
    return True


def try_rules_fast_answer(
    question: str,
    ctx: Any,
    *,
    previous: Optional[Understanding] = None,
) -> Optional[Answer]:
    """Return a grounded rules answer when the understander is confident."""
    understood = understand(question, previous)
    if not is_rules_fast_intent(understood.intent, question):
        return None
    if understood.intent == "DRIVER_PIT_INTENT" or understood.intent == "TYRE_CHOICE_NOW":
        from telemetry.voice_talkback.driver_intent import answer_driver_intent

        return answer_driver_intent(ctx, question, understood)
    if understood.intent == "PLAYER_LAP_HISTORY":
        from telemetry.voice_talkback.player_lap_speech import answer_player_lap_history

        return answer_player_lap_history(ctx, question, understood)
    spoken = answer_text(question, ctx, previous)
    spoken.text = clamp_spoken(spoken.text)
    spoken.details = {**spoken.details, "fast_path": True, "understanding": understood.__dict__}
    return spoken