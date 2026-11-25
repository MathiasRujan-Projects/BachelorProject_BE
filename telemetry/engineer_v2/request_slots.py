"""Deterministic extraction of requested answer slots from driver questions."""
from __future__ import annotations

import os
import re
from typing import Sequence

_GAP = re.compile(r"\bgap\b|\bdistanz|\bdistacco\b", re.I)
_GAP_AHEAD = re.compile(r"\b(ahead|in front|davanti)\b", re.I)
_GAP_BEHIND = re.compile(r"\b(behind|dietro)\b", re.I)
_TYRE_WEAR = re.compile(
    r"\b(wear|usura|degrad)\b|(?:tyre|tire|gomm).{0,20}\b(wear|usura)\b|\brear\s+tyr",
    re.I,
)
_COMPOUND = re.compile(
    r"\bcompound\b|\bmescol\w*\b|\bgomm\w*\b|"
    r"\b(soft|medium|hard|inter|wet|morbid|morbide|medi|medie|dure|dur)\w*\b|\bc[0-6]\b",
    re.I,
)
_OPPONENT = re.compile(r"\b(opponent|car ahead|ahead car|davanti|dietro|his|their)\b", re.I)
_FUEL = re.compile(r"\bfuel\b|\bbenzin", re.I)
_PIT = re.compile(r"\bpit window\b|\b(window)\b.*\bpit\b", re.I)

_ITALIAN = re.compile(
    r"\b(distanza|distacco|davanti|dietro|gomm\w*|mescol\w*|usura|benzin|pioggia|"
    r"voglio|vorrei|medie|morbide|dure|fermarmi|prossimo|giro|entro|rientro|"
    r"mi senti|senti|copi)\b",
    re.I,
)


def detect_radio_language(question: str) -> str:
    if _ITALIAN.search(question or ""):
        return "it"
    return "en"


def answer_italian_enabled() -> bool:
    """Spoken answers in Italian only when explicitly opted in (exam default is English)."""
    return (os.getenv("F1_ANSWER_ITALIAN") or "0").strip().lower() in {"1", "true", "yes", "on"}


def answer_language(question: str) -> str:
    """Locale for spoken/written answers; understanding may still use ``detect_radio_language``."""
    if answer_italian_enabled() and detect_radio_language(question) == "it":
        return "it"
    return "en"


def extract_request_slots(question: str) -> tuple[str, ...]:
    q = " ".join(str(question or "").split())
    if not q:
        return ()
    slots: list[str] = []
    has_gap = bool(_GAP.search(q))
    ahead = bool(_GAP_AHEAD.search(q))
    behind = bool(_GAP_BEHIND.search(q))
    if has_gap:
        if ahead or not behind:
            slots.append("gap_ahead")
        if behind:
            slots.append("gap_behind")
    elif ahead:
        slots.append("gap_ahead")
    if _TYRE_WEAR.search(q):
        slots.append("tyre_wear")
    elif _COMPOUND.search(q) and not _OPPONENT.search(q):
        slots.append("tyre_wear")
    opponent_compound = _COMPOUND.search(q) and (
        _OPPONENT.search(q)
        or (behind and not _TYRE_WEAR.search(q))
        or (ahead and not _TYRE_WEAR.search(q) and has_gap)
    )
    if opponent_compound:
        if behind:
            slots.append("opponent_compound_behind")
        elif ahead:
            slots.append("opponent_compound_ahead")
        elif _OPPONENT.search(q):
            slots.append("opponent_compound_ahead")
    if _FUEL.search(q):
        slots.append("fuel_margin")
    if _PIT.search(q):
        slots.append("pit_window")
    return _dedupe(slots)


def _dedupe(items: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)