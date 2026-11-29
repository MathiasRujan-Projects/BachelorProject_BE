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
_LAP_CLOCK_TOKEN = re.compile(r"\b\d{1,2}:\d{2}\.\d{1,3}\b")
def max_spoken_chars() -> int:
    raw = (os.getenv("F1_TTS_MAX_CHARS") or "320").strip()
    try:
        value = int(raw)
    except ValueError:
        value = 320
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
    from telemetry.engineer_v2.radio_sentence import _SENTENCE_BOUNDARY

    sentences = [s.strip() for s in _SENTENCE_BOUNDARY.split(spoken) if s.strip()]
    if not sentences:
        sentences = [spoken]
    kept: list[str] = []
    used = 0
    for sent in sentences:
        piece = sent if sent[-1:] in ".!?" else f"{sent}."
        extra = len(piece) + (1 if kept else 0)
        if used + extra <= limit:
            kept.append(piece)
            used += extra
        else:
            break
    if kept:
        return " ".join(kept)
    ends = [m.end() for m in re.finditer(r"(?<!\d)[.!?]+(?!\d)(?=\s+|$)", spoken)]
    best = ""
    for end in ends:
        chunk = spoken[:end].strip()
        if len(chunk) <= limit:
            best = chunk
        else:
            break
    if best:
        return best
    trimmed = spoken[: limit - 1].rsplit(" ", 1)[0] if " " in spoken[:limit] else spoken[:limit]
    trimmed = trimmed.rstrip()
    if trimmed and trimmed[-1] not in ".!?":
        trimmed = f"{trimmed}."
    return trimmed


def expand_lap_clocks_for_tts(text: str) -> str:
    """Replace colon lap clocks with word form for ElevenLabs (grounding text stays colon)."""
    from telemetry.engineer_v2.grounding_enrich import parse_lap_clock_ms
    from telemetry.voice_talkback.query import speak_lap_time

    def _replace(match: re.Match[str]) -> str:
        clock = match.group(0)
        ms = parse_lap_clock_ms(clock)
        if ms is None:
            return clock
        return speak_lap_time(ms)

    return _LAP_CLOCK_TOKEN.sub(_replace, str(text or ""))


def prepare_for_tts(text: str, max_chars: Optional[int] = None) -> str:
    return cap_spoken_text(expand_lap_clocks_for_tts(text), max_chars=max_chars)


def looks_like_raw_enum(text: str) -> bool:
    return bool(_ENUM_LINE.match(" ".join(str(text or "").split())))


def phase5_action_radio_map() -> dict[str, str]:
    return dict(_PHASE5_ACTION_RADIO)


__all__ = [
    "cap_spoken_text",
    "expand_lap_clocks_for_tts",
    "looks_like_raw_enum",
    "max_spoken_chars",
    "naturalize_spoken_text",
    "phase5_action_radio_map",
    "prepare_for_tts",
    "speak_phase5_action",
]