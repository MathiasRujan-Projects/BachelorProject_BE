"""Normalize and cap text before TTS — shared by talkback and V2 voice."""
from __future__ import annotations

import os
import re
from typing import Optional

# Phase 5 decision / call tokens → radio wording (never speak raw enums).
_PHASE5_ACTION_RADIO: dict[str, str] = {
    "BOX": "Box this lap.",
    "STAY_OUT": "Stay out.",
    "PUSH": "Push.",
    "MANAGE_TYRES": "Manage the tyres.",
    "MANAGE TYRES": "Manage the tyres.",
    "MANAGE_FUEL": "Save fuel.",
    "MANAGE FUEL": "Save fuel.",
    "ATTACK": "Attack mode.",
    "DEFEND": "Defend position.",
    "NO_ACTION": "Copy.",
    "NOT_AVAILABLE": "Copy, checking that.",
}

_ENUM_LINE = re.compile(r"^[A-Z][A-Z_][A-Z0-9_ ]*\.?$")
_TOKEN = re.compile(r"\b([A-Z][A-Z0-9_]{1,})(?:\s+[A-Z][A-Z0-9_]+)*\b")


def max_spoken_chars() -> int:
    raw = (os.getenv("F1_TTS_MAX_CHARS") or "220").strip()
    try:
        value = int(raw)
    except ValueError:
        value = 220
    return max(40, min(2000, value))


def speak_phase5_action(action: str) -> str:
    raw = str(action or "").strip()
    if not raw:
        return ""
    key = raw.replace(" ", "_").upper()
    if key in _PHASE5_ACTION_RADIO:
        return _PHASE5_ACTION_RADIO[key]
    space = raw.replace("_", " ")
    mapped = _PHASE5_ACTION_RADIO.get(space.upper().replace(" ", "_")) or _PHASE5_ACTION_RADIO.get(
        space.upper()
    )
    if mapped:
        return mapped
    return space if " " in space else f"{space.replace('_', ' ').title()}."


def naturalize_spoken_text(text: str) -> str:
    """Map enum-only lines and embedded Phase 5 tokens to radio wording."""
    spoken = " ".join(str(text or "").split())
    if not spoken:
        return spoken
    if _ENUM_LINE.match(spoken):
        key = spoken.rstrip(".").replace(" ", "_").upper()
        if key in _PHASE5_ACTION_RADIO:
            return _PHASE5_ACTION_RADIO[key]
        if key.replace("_", " ") in _PHASE5_ACTION_RADIO:
            return _PHASE5_ACTION_RADIO[key.replace("_", " ")]
        return "Copy, checking that."
    out = spoken
    for token, line in sorted(_PHASE5_ACTION_RADIO.items(), key=lambda item: -len(item[0])):
        if " " in token:
            out = re.sub(rf"\b{re.escape(token)}\b", line.rstrip("."), out, flags=re.I)
        else:
            out = re.sub(rf"\b{re.escape(token)}\b", line.rstrip("."), out)
    return " ".join(out.split())


def cap_spoken_text(text: str, max_chars: Optional[int] = None) -> str:
    """Hard cap length (~two sentences) before ElevenLabs."""
    spoken = naturalize_spoken_text(text)
    if not spoken:
        return spoken
    limit = max_chars if max_chars is not None else max_spoken_chars()
    if len(spoken) <= limit:
        return spoken
    trimmed = spoken[:limit].rstrip()
    if " " in trimmed:
        trimmed = trimmed.rsplit(" ", 1)[0]
    return f"{trimmed}."


def prepare_for_tts(text: str, max_chars: Optional[int] = None) -> str:
    return cap_spoken_text(text, max_chars=max_chars)


def looks_like_raw_enum(text: str) -> bool:
    return bool(_ENUM_LINE.match(" ".join(str(text or "").split())))


__all__ = [
    "cap_spoken_text",
    "looks_like_raw_enum",
    "max_spoken_chars",
    "naturalize_spoken_text",
    "prepare_for_tts",
    "speak_phase5_action",
]