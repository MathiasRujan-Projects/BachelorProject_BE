"""Split engineer radio lines for lower-latency TTS prefetch."""
from __future__ import annotations

import re

_SENTENCE_BOUNDARY = re.compile(r"(?<!\d)(?<=[.!?])\s+(?!\d)")


def first_complete_sentence(text: str) -> str:
    spoken = " ".join(str(text or "").split())
    if not spoken:
        return ""
    parts = _SENTENCE_BOUNDARY.split(spoken, maxsplit=1)
    first = parts[0].strip()
    if first and first[-1] not in ".!?":
        first = f"{first}."
    return first


def tts_chunks(text: str) -> tuple[str, ...]:
    """First sentence and remainder (one follow-up chunk), never the full line twice."""
    spoken = " ".join(str(text or "").split())
    if not spoken:
        return ()
    first = first_complete_sentence(spoken)
    if not first or first == spoken:
        return (spoken,)
    parts = _SENTENCE_BOUNDARY.split(spoken, maxsplit=1)
    remainder = parts[1].strip() if len(parts) > 1 else ""
    if not remainder:
        return (first,)
    return (first, remainder)