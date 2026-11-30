"""Deterministic racing-intent phrases. Longer phrases win inside an intent.

Word boundaries keep "gearbox" from becoming a pit call and "tyres" from
matching a laps-remaining question that also names the tyres.
"""
from __future__ import annotations

import re
from typing import Optional

INTENTS = (
    "GAP_LEADER",
    "GAP_TARGET",
    "DRIVER_LOOKUP",
    "GAP_TREND",
    "TARGET_LAP_TIME",
    "OVERTAKE_STRATEGY",
    "REPEAT_LAST_MESSAGE",
    "UNDERCUT_OPPORTUNITY",
    "OVERCUT_OPPORTUNITY",
    "PIT_REJOIN",
    "PIT_WINDOW",
    "SHOULD_BOX",
    "CURRENT_STRATEGY",
    "TYRE_LIFE",
    "FUEL_STATUS",
    "DAMAGE_STATUS",
    "WEATHER_STATUS",
    "RACE_CONTROL",
    "GAP_AHEAD",
    "GAP_BEHIND",
    "CAR_AHEAD",
    "CAR_BEHIND",
    "TYRE_STATUS",
    "RACE_LAPS_REMAINING",
    "CURRENT_POSITION",
    "CURRENT_WEATHER",
    "WEATHER_FORECAST",
    "RAIN_ETA",
    "RAIN_PROBABILITY",
    "TRACK_TEMPERATURE",
    "AIR_TEMPERATURE",
    "RAIN_BEFORE_PIT",
    "WEATHER_STRATEGY",
    "WET_TYRE_CHOICE",
    "NEXT_COMPOUND",
    "MFD_STATUS",
    "UNKNOWN_INTENT",
)

# Checked in this order. The first matching phrase wins.
PHRASES: dict[str, tuple[str, ...]] = {
    "REPEAT_LAST_MESSAGE": (
        "say that again",
        "what did you say",
        "come again",
        "say again",
        "repeat that",
        "repeat",
    ),
    "UNDERCUT_OPPORTUNITY": (
        "undercut the car ahead",
        "can we undercut",
        "could we undercut",
        "undercut",
    ),
    "OVERCUT_OPPORTUNITY": (
        "what about an overcut",
        "can we overcut",
        "could we overcut",
        "overcut",
    ),
    "PIT_REJOIN": (
        "where would we rejoin",
        "where do we rejoin",
        "where would we come out",
        "pit exit",
        "rejoin",
    ),
    "PIT_WINDOW": (
        "what's our pit window",
        "whats our pit window",
        "what is our pit window",
        "when should i pit",
        "when should we pit",
        "when do we pit",
        "when is the stop",
        "pit window",
    ),
    "SHOULD_BOX": (
        "should i box",
        "should we box",
        "do i box",
        "do we box",
        "shall i box",
        "box now",
        "time to box",
        "box this lap",
    ),
    "CURRENT_STRATEGY": (
        "what's our strategy",
        "whats our strategy",
        "what is our strategy",
        "what's the plan",
        "whats the plan",
        "what is the plan",
        "our plan",
        "strategy",
    ),
    "TYRE_LIFE": (
        "how many laps can these tyres",
        "how many laps can these tires",
        "how many laps can the tyres",
        "how many laps can the tires",
        "how long will these tyres",
        "how long will these tires",
        "how long will the tyres",
        "how long will the tires",
        "tyre life",
        "tire life",
        "laps left on these",
    ),
    "FUEL_STATUS": (
        "do i need to save fuel",
        "should i save fuel",
        "how's my fuel",
        "hows my fuel",
        "how is my fuel",
        "fuel",
    ),
    "DAMAGE_STATUS": (
        "how bad is the front wing",
        "front wing",
        "rear wing",
        "any damage",
        "damage",
        "drs",
    ),
    "RACE_CONTROL": (
        "safety car",
        "virtual safety car",
        "red flag",
        "yellow flag",
        "vsc",
    ),
    "GAP_LEADER": (
        "gap to the leader",
        "gap with the leader",
        "how far from the leader",
        "distance to the leader",
        "distacco dal leader",
        "distanza dal leader",
    ),
    "DRIVER_LOOKUP": (
        "where is",
        "dove e",
        "dov e",
    ),
    "GAP_TREND": (
        "am i gaining",
        "are we gaining",
        "how much time have i gained",
        "closing on",
        "dropping back",
    ),
    "TARGET_LAP_TIME": (
        "target lap",
        "what is my target",
        "what is our target",
        "what is our next target",
        "what is my next target",
        "lap time do i need",
        "lap time to catch",
    ),
    "OVERTAKE_STRATEGY": (
        "pass the cars ahead",
        "wait until they pit",
        "overtake or wait",
    ),
    "GAP_AHEAD": (
        "how close is the car ahead",
        "what's the gap ahead",
        "whats the gap ahead",
        "what is the gap ahead",
        "gap ahead",
        "gap in front",
        "how close ahead",
    ),
    "GAP_BEHIND": (
        "how close is the car behind",
        "what's the gap behind",
        "whats the gap behind",
        "gap behind",
        "how close behind",
    ),
    "CAR_AHEAD": (
        "who's in front",
        "whos in front",
        "who is in front",
        "who's ahead",
        "whos ahead",
        "who is ahead",
        "car ahead",
    ),
    "CAR_BEHIND": (
        "who's behind me",
        "whos behind me",
        "who is behind me",
        "who's behind",
        "whos behind",
        "who is behind",
        "car behind",
    ),
    "NEXT_COMPOUND": (
        "what tyres should we use",
        "what tires should we use",
        "which tyres next",
        "which compound",
        "tyres should we use next",
    ),
    "MFD_STATUS": (
        "change the tyres on the mfd",
        "mfd selection",
        "pit stop confirmed",
        "is the pit stop confirmed",
        "confirm the pit",
    ),
    "TYRE_STATUS": (
        "how are my tyres",
        "how are my tires",
        "how's my tyres",
        "hows my tyres",
        "tyre wear",
        "tire wear",
        "degradation",
        "tyres",
        "tires",
        "deg",
    ),
    "RACE_LAPS_REMAINING": (
        "how many laps remaining",
        "how many laps left",
        "laps remaining",
        "laps to go",
        "laps left",
        "how many laps",
    ),
    "CURRENT_POSITION": (
        "what position am i",
        "what position are we",
        "which position",
        "current position",
        "my position",
        "where am i",
        "race position",
    ),
    "WEATHER_FORECAST": (
        "what is the weather forecast",
        "whats the weather forecast",
        "what's the forecast",
        "whats the forecast",
        "weather forecast",
        "is it going to rain",
        "going to rain",
        "forecast",
    ),
    "RAIN_ETA": (
        "when is the rain coming",
        "when will it rain",
        "when is the rain",
        "when's the rain",
        "whens the rain",
    ),
    "RAIN_PROBABILITY": (
        "chance of rain",
        "rain probability",
        "how likely is rain",
        "how likely is the rain",
    ),
    "TRACK_TEMPERATURE": (
        "track temperature",
        "track temp",
    ),
    "AIR_TEMPERATURE": (
        "air temperature",
        "air temp",
    ),
    "RAIN_BEFORE_PIT": (
        "rain before our pit",
        "rain before the stop",
        "rain before we pit",
        "will it rain before",
    ),
    "WEATHER_STRATEGY": (
        "wait for the rain",
        "switch to intermediates",
        "switching to intermediates",
        "should we wait",
        "weather strategy",
    ),
    "CURRENT_WEATHER": (
        "what's the weather",
        "whats the weather",
        "how is the weather",
        "how's the weather",
        "hows the weather",
        "weather",
    ),
    "WET_TYRE_CHOICE": (
        "put on the inters",
        "box for inters",
        "pit for wets",
        "switch to wets",
        "what if we box for inters",
    ),
}


def normalize(text: str) -> str:
    raw = str(text or "").lower().replace("'", "")
    raw = raw.replace("’", "")
    cleaned = re.sub(r"[^a-z0-9]+", " ", raw)
    return " ".join(cleaned.split())


def classify(text: str) -> str:
    q = normalize(text)
    if not q:
        return "UNKNOWN_INTENT"
    for intent, phrases in PHRASES.items():
        ordered = sorted(phrases, key=len, reverse=True)
        for phrase in ordered:
            if re.search(r"\b" + re.escape(normalize(phrase)) + r"\b", q):
                return intent
    return "UNKNOWN_INTENT"


def intent_or_unknown(value: Optional[str]) -> str:
    if value in INTENTS:
        return str(value)
    return "UNKNOWN_INTENT"
