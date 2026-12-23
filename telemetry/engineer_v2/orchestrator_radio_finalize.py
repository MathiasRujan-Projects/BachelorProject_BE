"""Lightweight radio reply shaping after guards (Build 2.3)."""
from __future__ import annotations

import re
from typing import Any, Optional

_EXPLAIN_Q = re.compile(
    r"\b(?:why|explain|perch[eé]|spiega|per\s+quale\s+motivo)\b",
    re.I,
)
_OPERATIONAL = re.compile(
    r"\b(?:box(?:\s+this\s+lap)?|stay(?:ing)?\s+out|mediums?|softs?|hards?|inters?|wets?|target\s+lap)\b",
    re.I,
)
_GROUNDED_SECOND = re.compile(
    r"\d|(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|percent|seconds?|laps?|point)",
    re.I,
)


def strip_leading_question_echo(question: str, spoken: str) -> str:
    """Remove only a clear standalone echo clause, never the substantive answer."""
    q = " ".join(str(question or "").split()).strip()
    s = " ".join(str(spoken or "").split()).strip()
    if not q or not s:
        return s
    if re.match(r"^you asked\b", s, re.I):
        match = re.match(r"^you asked[^.!?]*[.!?]\s+(.+)$", s, re.I | re.S)
        if match and match.group(1).strip():
            return match.group(1).strip()
        return s
    core = q.rstrip("?").strip()
    esc = re.escape(core)
    match = re.match(rf"^{esc}\s*\?\s*[,;:.!?]?\s+(.+)$", s, re.I)
    if match and match.group(1).strip():
        return match.group(1).strip()
    match = re.match(rf"^{esc}\s*[,;:.!?]\s+(.+)$", s, re.I)
    if match and match.group(1).strip():
        return match.group(1).strip()
    return s


def cap_radio_sentences(
    question: str,
    spoken: str,
    *,
    facts: Optional[Any] = None,
) -> str:
    """Default one sentence; keep two when strategic, multipart, operational, or grounded."""
    from telemetry.engineer_v2.request_slots import extract_request_slots

    text = " ".join(str(spoken or "").split())
    if not text:
        return text
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text) if p.strip()]
    if not parts:
        return text
    if len(parts) == 1:
        return text
    allow_two = _EXPLAIN_Q.search(question or "") is not None
    multipart = len(extract_request_slots(question)) > 1
    limit = 1
    if allow_two or multipart:
        limit = 2
    operational = _OPERATIONAL.search(parts[0]) or _OPERATIONAL.search(parts[1])
    if facts is not None and getattr(facts, "decision_fresh", False) and getattr(facts, "action", None):
        operational = True
    grounded_second = bool(_GROUNDED_SECOND.search(parts[1]))
    if operational or grounded_second:
        limit = max(limit, 2)
    if limit >= 2 and len(parts) == 2:
        return text
    clipped = " ".join(parts[:limit])
    if clipped and clipped[-1] not in ".!?":
        clipped += "."
    return clipped


def finalize_radio_reply(
    question: str,
    spoken: str,
    *,
    facts: Optional[Any] = None,
) -> str:
    out = strip_leading_question_echo(question, spoken)
    return cap_radio_sentences(question, out, facts=facts)


__all__ = ["cap_radio_sentences", "finalize_radio_reply", "strip_leading_question_echo"]