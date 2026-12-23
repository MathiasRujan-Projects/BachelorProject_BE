"""Filter decision-engine diagnostic strings before they reach driver radio."""
from __future__ import annotations

import re

_INTERNAL_REASON = re.compile(
    r"(?:"
    r"tie[- ]margin\b"
    r"|min[_ ]mode[_ ]score"
    r"|highest score among"
    r"|lap is not green"
    r"|race[- ]pace actions"
    r"|BOX score beat"
    r"|NO_ACTION was top"
    r"|best mode\b"
    r"|no applicable mode"
    r"|default STAY_OUT on green"
    r")",
    re.I,
)

_INTERNAL_SENTENCE = re.compile(
    r"(?:"
    r"tie[- ]margin between\b[^.!?]*[.!?]?"
    r"|(?:stay out\.?\s*)?best mode\b[^.!?]*min[_ ]mode[_ ]score[^.!?)]*(?:\([^)]*\))?[^.!?]*[.!?]?"
    r"|below min[_ ]mode[_ ]score\s*\([^)]*\)[^.!?]*[.!?]?"
    r"|lap is not green\b[^.!?]*[.!?]?"
    r"|highest score among applicable modes\b[^.!?]*[.!?]?"
    r"|;\s*prefer\s*\.?"
    r"|below min[_ ]mode[_ ]score\s*\([^)]*\)"
    r")",
    re.I,
)


def decision_reason_is_internal(reason: str) -> bool:
    raw = str(reason or "").strip()
    if not raw:
        return False
    return bool(_INTERNAL_REASON.search(raw))


def scrub_internal_decision_sentences(text: str) -> str:
    out = str(text or "")
    out = _INTERNAL_SENTENCE.sub("", out)
    out = re.sub(r"\bprefer\s*\.", "", out, flags=re.I)
    return " ".join(out.split())