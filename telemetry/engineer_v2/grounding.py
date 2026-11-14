"""Reject an answer that is not supported by the snapshot.

Numbers in the reply must appear in the snapshot. A pit word is rejected
when it is not the current Phase 5 call. Compound, weather, and race-control
words must match the snapshot text. Replies that are too long for the radio
are rejected so the caller can fall back to the rules line.
"""

from __future__ import annotations

import re
from typing import Optional

from telemetry.engineer_v2.facts import Fact
from telemetry.engineer_v2.snapshot import RaceSnapshot

MAX_CHARS = 160
MAX_WORDS = 28

_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_COMPOUND_WORDS = (
    "intermediates",
    "intermediate",
    "softs",
    "mediums",
    "hards",
    "inters",
    "wets",
    "soft",
    "medium",
    "hard",
    "inter",
    "wet",
    "c0",
    "c1",
    "c2",
    "c3",
    "c4",
    "c5",
    "c6",
)
_WEATHER_WORDS = ("overcast", "cloud", "clear", "storm", "rain")


def format_number(value: float) -> str:
    return f"{value:.10g}"


def validate(text: str, snapshot: RaceSnapshot) -> tuple[bool, Optional[str]]:
    reply = " ".join(str(text or "").split())
    if not reply:
        return False, "empty"
    if "!" in reply:
        return False, "not_calm"
    if len(reply) > MAX_CHARS or len(reply.split()) > MAX_WORDS:
        return False, "too_long"
    allowed = allowed_numbers(snapshot)
    # "Phase 5" is the name of the pit-call authority, not a measured lap or gap.
    measured = re.sub(r"\bphase\s+5\b", "phase five", reply, flags=re.IGNORECASE)
    for token in _NUMBER.findall(measured):
        if token not in allowed:
            return False, "number_not_in_snapshot"
    conflict = _pit_conflict(reply, snapshot.phase5_decision)
    if conflict:
        return False, conflict
    claim = _unsupported_claim(reply, snapshot)
    if claim:
        return False, claim
    return True, None


def allowed_numbers(snapshot: RaceSnapshot) -> set[str]:
    found: set[str] = set()

    def walk(value: object) -> None:
        if isinstance(value, bool):
            return
        if isinstance(value, int):
            found.add(str(value))
        elif isinstance(value, float):
            found.add(format_number(value))
            if value.is_integer():
                found.add(str(int(value)))
        elif isinstance(value, str):
            found.update(_NUMBER.findall(value))
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)

    for fact in snapshot.facts().values():
        if fact.value is None:
            continue
        walk(fact.value)
    return found


def _pit_conflict(text: str, decision: Fact) -> Optional[str]:
    lower = text.lower()
    says_box = re.search(r"\bbox\b", lower) is not None
    says_stay = "stay out" in lower
    action = decision.value if decision.fresh and decision.value in ("BOX", "STAY_OUT") else None
    if action == "STAY_OUT":
        if says_box and not says_stay:
            return "box_overrides_stay_out"
        if says_box and says_stay and lower.find("box") < lower.find("stay out"):
            return "box_overrides_stay_out"
    elif action == "BOX":
        if says_stay and not says_box:
            return "stay_overrides_box"
    elif says_box or says_stay:
        return "pit_call_without_phase5"
    return None


def _unsupported_claim(text: str, snapshot: RaceSnapshot) -> Optional[str]:
    lower = text.lower()
    compound_stems = _stems(_fact_text(snapshot.tyre_compound))
    for word in _COMPOUND_WORDS:
        if re.search(r"\b" + word + r"\b", lower) and _stem(word) not in compound_stems:
            return "compound_not_in_snapshot"
    weather = _fact_text(snapshot.weather) + " " + _fact_text(snapshot.rain_percentage)
    for word in _WEATHER_WORDS:
        if word == "rain" and "rain forecast" in lower and snapshot.rain_percentage.value is not None:
            continue
        if re.search(r"\b" + word + r"\b", lower) and word not in weather:
            return "weather_not_in_snapshot"
    return _track_claim(lower, snapshot)


def _track_claim(lower: str, snapshot: RaceSnapshot) -> Optional[str]:
    status = _fact_text(snapshot.track_status)
    if "red flag" in lower and status != "red":
        return "track_not_in_snapshot"
    if ("virtual safety car" in lower or re.search(r"\bvsc\b", lower)) and status != "vsc":
        return "track_not_in_snapshot"
    if "safety car" in lower and "virtual safety car" not in lower and status != "sc":
        return "track_not_in_snapshot"
    if re.search(r"\bgreen\b", lower) and status != "green":
        return "track_not_in_snapshot"
    return None


def _fact_text(fact: Fact) -> str:
    if not fact.fresh or fact.value is None:
        return ""
    return str(fact.value).lower()


def _stem(word: str) -> str:
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def _stems(text: str) -> set[str]:
    return {_stem(token) for token in re.findall(r"[a-z0-9]+", text)}
