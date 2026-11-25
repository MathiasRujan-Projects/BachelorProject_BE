"""Lightweight radio reply shaping after guards (Build 2.3)."""
from __future__ import annotations

import re

_EXPLAIN_Q = re.compile(
    r"\b(?:why|explain|perch[eé]|spiega|per\s+quale\s+motivo)\b",
    re.I,
)


def _normalize_words(text: str) -> list[str]:
    raw = re.sub(r"[^a-z0-9\s]", " ", str(text or "").lower())
    stop = frozenset({"a", "an", "the", "is", "are", "we", "i", "my", "me", "us", "do", "does", "did"})
    return [w for w in raw.split() if w and w not in stop]


def strip_leading_question_echo(question: str, spoken: str) -> str:
    """Remove a leading parrot of the driver question."""
    q_words = _normalize_words(question)
    if len(q_words) < 2:
        return spoken.strip()
    s_words = _normalize_words(spoken)
    if len(s_words) < len(q_words):
        return spoken.strip()
    match_len = 0
    for index, word in enumerate(q_words):
        if index >= len(s_words) or s_words[index] != word:
            break
        match_len += 1
    if match_len < max(3, len(q_words) - 1):
        return spoken.strip()
    # Drop echoed prefix in the original spoken string by word count.
    parts = spoken.split()
    if match_len >= len(parts):
        return spoken.strip()
    trimmed = " ".join(parts[match_len:]).lstrip(" ,:-")
    if trimmed and trimmed[0].islower():
        trimmed = trimmed[0].upper() + trimmed[1:]
    return trimmed.strip()


def cap_radio_sentences(question: str, spoken: str) -> str:
    """One sentence by default; two short sentences only for why/explain questions."""
    from telemetry.engineer_v2.request_slots import extract_request_slots

    text = " ".join(str(spoken or "").split())
    if not text:
        return text
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text) if p.strip()]
    if not parts:
        return text
    allow_two = _EXPLAIN_Q.search(question or "") is not None
    multipart = len(extract_request_slots(question)) > 1
    limit = 2 if (allow_two or multipart) else 1
    clipped = " ".join(parts[:limit])
    if clipped and clipped[-1] not in ".!?":
        clipped += "."
    return clipped


def finalize_radio_reply(question: str, spoken: str) -> str:
    out = strip_leading_question_echo(question, spoken)
    return cap_radio_sentences(question, out)


__all__ = ["cap_radio_sentences", "finalize_radio_reply", "strip_leading_question_echo"]