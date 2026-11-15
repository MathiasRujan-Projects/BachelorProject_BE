"""Split engineer radio lines for lower-latency TTS prefetch."""
from __future__ import annotations

import re

_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+")


def first_complete_sentence(text: str) -> str:
    spoken = " ".join(str(text or "").split())
    if not spoken:
        return ""
    parts = _SENTENCE_BOUNDARY.split(spoken, maxsplit=1)
    first = parts[0].strip()
    if first and first[-1] not in ".!?":
        first = f"{first}."
    return first