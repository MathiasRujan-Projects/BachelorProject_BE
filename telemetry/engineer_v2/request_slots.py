"""Deterministic extraction of requested answer slots from driver questions."""
from __future__ import annotations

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
    r"voglio|vorrei|medie|morbide|dure|fermarmi|prossimo|giro|entro|rientro|box|"
    r"mi senti|senti|copi)\b",
    re.I,
)


def detect_radio_language(question: str) -> str:
    if _ITALIAN.search(question or ""):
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
    if _COMPOUND.search(q):
        if behind or (_OPPONENT.search(q) and not ahead):
            slots.append("opponent_compound_behind")
        else:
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