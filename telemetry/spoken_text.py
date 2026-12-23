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
_LAP_TIME_CONTEXT = re.compile(
    r"\b(?:last\s+lap|lap\s+was|lap\s+is|fastest\s+lap|best\s+lap|target\s+lap|your\s+lap|lap\s+time)\b",
    re.I,
)
_LAP_DELTA_GUARD = re.compile(
    r"\b(?:faster|slower|behind|ahead|per\s+lap|delta|than\s+the|to\s+the\s+leader|off\s+the)\b",
    re.I,
)
_RAW_LAP_SECONDS = re.compile(r"\b(\d{2,3}\.\d{1,3})\s*seconds?\b", re.I)
_RAW_LAP_SECONDS_HYPHEN = re.compile(
    r"\b(\d{2,3}\.\d{1,3})-seconds?(?:\s+last\s+lap)?\b",
    re.I,
)
_RAW_LAP_S_SUFFIX = re.compile(r"\b(\d{2,3}\.\d{1,3})s\b", re.I)
_PHASE_SAYS = re.compile(r"\bPhase\s+\d+\s+says\s+", re.I)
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


def _raw_seconds_is_lap_time(text: str, start: int, end: int, seconds: float) -> bool:
    if seconds < 60.0:
        return False
    tail = text[end : end + 48]
    if _LAP_DELTA_GUARD.search(tail):
        return False
    window = text[max(0, start - 72) : end]
    if _LAP_TIME_CONTEXT.search(window):
        return True
    if re.search(r"\b(?:was|is|about)\s*$", text[max(0, start - 24) : start], re.I):
        return True
    if re.search(r"\bgap\b", window, re.I) and not _LAP_TIME_CONTEXT.search(window):
        return False
    return False


def normalize_raw_lap_times_in_text(text: str) -> str:
    """Rewrite LLM or legacy raw seconds (>= 60s) in lap-time clauses to m:ss display clocks."""
    from telemetry.engineer_v2.grounding_enrich import display_lap_time

    def _sub_seconds(match: re.Match[str]) -> str:
        val = float(match.group(1))
        if not _raw_seconds_is_lap_time(text, match.start(), match.end(), val):
            return match.group(0)
        return display_lap_time(int(round(val * 1000)))

    def _sub_suffix(match: re.Match[str]) -> str:
        val = float(match.group(1))
        if not _raw_seconds_is_lap_time(text, match.start(), match.end(), val):
            return match.group(0)
        return display_lap_time(int(round(val * 1000)))

    out = _RAW_LAP_SECONDS.sub(_sub_seconds, str(text or ""))
    out = _RAW_LAP_SECONDS_HYPHEN.sub(_sub_seconds, out)
    return _RAW_LAP_S_SUFFIX.sub(_sub_suffix, out)


def scrub_phase_labels_in_radio(text: str) -> str:
    """Drop internal phase labels from driver-facing lines."""
    out = _PHASE_SAYS.sub("", str(text or ""))
    return " ".join(out.split())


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
    "normalize_raw_lap_times_in_text",
    "phase5_action_radio_map",
    "prepare_for_tts",
    "scrub_phase_labels_in_radio",
    "speak_phase5_action",
]