"""Expand terse follow-ups using dialogue context (Build 2.3 Bahrain fixes)."""
from __future__ import annotations

import re
from typing import Optional

from telemetry.engineer_v2.contract import (
    REFERENT_CAR_AHEAD,
    REFERENT_CAR_BEHIND,
    REFERENT_PIT,
    REFERENT_TYRES,
    Dialogue,
)
from telemetry.engineer_v2.memory import resolve_reference

_WHY_ONLY = re.compile(r"^(?:why|perch[eé]|perche|explain)\s*\??$", re.I)
_WITH_WHO = re.compile(r"^(?:with who|with whom|who with|con chi)\s*\??$", re.I)
_IN_HOW_MUCH = re.compile(r"^in how much time\??$", re.I)
_MINE = re.compile(
    r"^(?:what about mine|and mine|how about mine|and what about mine)\s*\??$",
    re.I,
)
_HIM = re.compile(r"^(?:and )?(?:him|her|lui|lei)\s*\??$", re.I)
_DEFINE_MANAGEABLE = re.compile(
    r"^(?:define manageable|what does manageable mean|you said manageable)\s*\??$",
    re.I,
)
_DELTA = re.compile(r"^(?:so )?what(?:'s| is) the difference between those\s*\??$", re.I)
_LAP_COMPARE_FOLLOW = re.compile(
    r"\b(is it|was it)\b.*\b(faster|slower)\b.*\b(my last lap|my lap)\b",
    re.I,
)
_WAS_FASTER_SLOWER = re.compile(r"^was it (?:faster|slower)(?: or (?:faster|slower))?\s*\??$", re.I)
_COMPARED_TO_MINE = re.compile(r"\b(?:and )?compared to mine\b", re.I)
_CAR_NUMBER_IN_QUESTION = re.compile(
    r"\b(car\s+(?:number\s*)?\d{1,2}|number\s+\d{1,2}|macchina\s+\d{1,2})\b",
    re.I,
)


def _last_driver_question(dialogue: Dialogue) -> Optional[str]:
    if not dialogue.recent_questions:
        return None
    return str(dialogue.recent_questions[-1] or "").strip() or None


def _last_spoken_summary(dialogue: Dialogue) -> str:
    if not dialogue.recent_spoken:
        return ""
    return str(dialogue.recent_spoken[-1].text or "").strip()


def expand_follow_up_question(question: str, dialogue: Optional[Dialogue]) -> str:
    """Rewrite pronoun-only or why-only lines into a full question when context allows."""
    raw = " ".join(str(question or "").split())
    if not raw or dialogue is None:
        return raw
    folded = raw.lower().strip(" ?.!")
    prior_q = _last_driver_question(dialogue)
    prior_text = _last_spoken_summary(dialogue)
    referent = dialogue.last_referent

    if _WHY_ONLY.match(raw.strip()):
        if referent == REFERENT_PIT or (
            prior_q and re.search(r"\b(box|pit|stop|stay out|strategy|one[- ]stop|two[- ]stop)\b", prior_q, re.I)
        ):
            return "Why one stop instead of two?"
        if prior_q:
            return f"Why? Regarding: {prior_q}"
        if referent == REFERENT_PIT and prior_text:
            return f"Why? {prior_text}"
        if prior_text:
            return f"Why did you say: {prior_text}"

    if _MINE.match(raw.strip()):
        if prior_q and re.search(r"\blast lap\b", prior_q, re.I):
            return "What was my last lap time?"
        if prior_q and re.search(r"\bgap\b", prior_q, re.I):
            return "What is the gap to me on that same metric?"
        return "What was my last lap time?"

    if _IN_HOW_MUCH.match(raw.strip()):
        if prior_q and re.search(r"\bgap|gaining|losing|ahead|behind\b", prior_q, re.I):
            return f"How much did the gap change? Follow-up: {prior_q}"

    if _HIM.match(raw.strip()) or _WITH_WHO.match(raw.strip()):
        resolution = resolve_reference(raw, dialogue)
        intent = resolution.intent_text or raw
        if resolution.referent == REFERENT_CAR_AHEAD:
            if prior_q and re.search(r"\bgain|gained|delta|difference\b", prior_q, re.I):
                return f"How much have I gained on the car ahead in the last lap? Context: {prior_q}"
            return "What is the gap to the car ahead?"
        if resolution.referent == REFERENT_CAR_BEHIND:
            return "What is the gap to the car behind?"
        if prior_q and re.search(r"\b(fastest|slower|pace)\b", prior_q, re.I):
            return f"Compared with whom? Follow-up to: {prior_q}"
        if prior_q:
            return f"About the other driver in: {prior_q}"

    if _DEFINE_MANAGEABLE.match(raw.strip()) or (
        "manageable" in folded and "tyre" in (prior_text + " " + (prior_q or "")).lower()
    ):
        return "What do you mean by tyre wear is manageable? Give wear percentage or laps left."

    if _DELTA.match(raw.strip()) and prior_q:
        return f"What is the lap time difference? Follow-up to: {prior_q}"

    if prior_q and _COMPARED_TO_MINE.search(folded):
        return f"{prior_q} compared to mine"

    if prior_q and (
        _LAP_COMPARE_FOLLOW.search(raw)
        or _WAS_FASTER_SLOWER.match(raw.strip())
        or (
            re.search(r"\b(faster|slower)\b", folded)
            and re.search(r"\b(my last lap|my lap)\b", folded)
        )
    ):
        car_bit = _CAR_NUMBER_IN_QUESTION.search(prior_q)
        rival = getattr(dialogue, "last_lap_rival", None)
        if car_bit is not None:
            target = car_bit.group(0)
        elif rival is not None and rival.race_number is not None:
            target = f"car number {rival.race_number}"
        elif rival is not None and rival.name:
            target = str(rival.name)
        else:
            target = None
        if target:
            return f"Is {target} last lap faster or slower than my last lap?"
        return f"{raw} compared to my last lap. Context: {prior_q}"

    if referent == REFERENT_TYRES and re.search(r"\bwhy\b", folded):
        return prior_q or "Why this tyre call?"

    merged = resolve_reference(raw, dialogue)
    if merged.intent_text and merged.intent_text != raw and len(merged.intent_text) > len(raw) + 4:
        return merged.intent_text
    return raw


__all__ = ["expand_follow_up_question"]