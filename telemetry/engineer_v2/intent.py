"""Coarse intent for one driver question.

The live push-to-talk path keeps its own phrase list. This classifier is the
V2 conversation layer: five intents, plus a topic the rules answer uses.
Matching is deterministic and does not call a model.
"""

from __future__ import annotations

import re

STATUS = "status_query"
STRATEGY = "strategy_question"
CAR_ISSUE = "car_issue"
CHIT_CHAT = "chit_chat"
UNKNOWN = "unknown"

INTENTS = (STATUS, STRATEGY, CAR_ISSUE, CHIT_CHAT, UNKNOWN)


def normalize(text: str) -> str:
    raw = str(text or "").lower().replace("'", "").replace("\u2019", "").replace("`", "")
    cleaned = re.sub(r"[^a-z0-9]+", " ", raw)
    return " ".join(cleaned.split())


def classify(text: str) -> tuple[str, str]:
    """Return ``(intent, topic)``. The first matching group wins."""
    q = normalize(text)
    if not q:
        return UNKNOWN, "unknown"
    for phrases, intent, topic in _RULES:
        for phrase in phrases:
            if re.search(r"\b" + re.escape(phrase) + r"\b", q):
                return intent, topic
    return UNKNOWN, "unknown"


# Longer phrases are listed first inside a topic. Topics that must beat a
# shorter overlap (a pit question that also says "tyres") come first.
_RULES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (
        (
            "should i box",
            "should we box",
            "should i pit",
            "should we pit",
            "do i box",
            "do we box",
            "do i pit",
            "do we pit",
            "box this lap",
            "box now",
            "pit now",
            "time to box",
            "time to pit",
        ),
        STRATEGY,
        "should_pit",
    ),
    (
        (
            "pit window",
            "when should i pit",
            "when should we pit",
            "when do we pit",
            "when do i pit",
            "when is the stop",
        ),
        STRATEGY,
        "pit_window",
    ),
    (
        (
            "what is our strategy",
            "whats our strategy",
            "what is the plan",
            "whats the plan",
            "our strategy",
            "the strategy",
            "strategy",
        ),
        STRATEGY,
        "strategy",
    ),
    (
        (
            "front wing",
            "rear wing",
            "any damage",
            "wing damage",
            "how is the car",
            "hows the car",
            "car issue",
            "puncture",
            "gearbox",
            "engine damage",
            "drs fault",
            "damage",
        ),
        CAR_ISSUE,
        "damage",
    ),
    (
        (
            "gap to the car ahead",
            "gap to the car in front",
            "whats my gap to the car ahead",
            "what is my gap to the car ahead",
            "whats the gap ahead",
            "what is the gap ahead",
            "how close is the car ahead",
            "gap ahead",
            "car ahead",
            "car in front",
        ),
        STATUS,
        "gap_ahead",
    ),
    (
        (
            "gap to the car behind",
            "whats the gap behind",
            "what is the gap behind",
            "how close is the car behind",
            "gap behind",
            "car behind",
        ),
        STATUS,
        "gap_behind",
    ),
    (
        (
            "how are the tyres",
            "how are the tires",
            "how are my tyres",
            "how are my tires",
            "tyre wear",
            "tire wear",
            "tyres",
            "tires",
            "tyre",
            "tire",
        ),
        STATUS,
        "tyres",
    ),
    (
        (
            "how much fuel",
            "hows my fuel",
            "how is my fuel",
            "fuel left",
            "fuel",
        ),
        STATUS,
        "fuel",
    ),
    (
        (
            "chance of rain",
            "rain percentage",
            "whats the weather",
            "what is the weather",
            "how is the weather",
            "hows the weather",
            "weather",
            "rain",
        ),
        STATUS,
        "weather",
    ),
    (
        (
            "safety car",
            "virtual safety car",
            "red flag",
            "vsc",
        ),
        STATUS,
        "race_control",
    ),
    (
        (
            "what position am i",
            "what position are we",
            "my position",
            "where am i",
            "position",
        ),
        STATUS,
        "position",
    ),
    (
        (
            "how many laps",
            "laps left",
            "what lap",
            "which lap",
        ),
        STATUS,
        "laps",
    ),
    (
        (
            "how is the ers",
            "hows the ers",
            "ers",
            "battery",
        ),
        STATUS,
        "ers",
    ),
    (
        (
            "what did you say",
            "say again",
            "repeat that",
            "repeat",
        ),
        STATUS,
        "recent_radio",
    ),
    (
        (
            "how are we",
            "status",
            "full update",
        ),
        STATUS,
        "status_general",
    ),
    (
        (
            "how are you",
            "thank you",
            "thanks",
            "good job",
            "radio check",
            "you there",
            "hello",
            "hey",
            "hi",
            "cheers",
            "copy",
        ),
        CHIT_CHAT,
        "chit_chat",
    ),
)
