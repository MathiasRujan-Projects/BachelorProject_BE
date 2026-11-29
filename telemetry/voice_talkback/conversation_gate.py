"""Empty / junk transcript gate for PTT (Block 4)."""
from __future__ import annotations

import re
import time
from typing import Any

_WHISPER_LEAK = re.compile(
    r"\b(box|pit|undercut|overcut|tyres?|compound|mediums?|softs?|hards?)\b.*\b(box|pit)\b",
    re.I,
)
_PLAYFUL = (
    "Didn't catch that, mate.",
    "Say again?",
    "Missed that one.",
    "Come again?",
)

_GATE_INTENT = "TRANSCRIPT_GATE"
_GATE_COOLDOWN_S = 10.0
_REPEAT_EXPIRE_S = 5.0
_last_gate_ts: dict[str, float] = {}
_question_counts: dict[str, dict[str, int]] = {}
_SHORT_RADIO_OK = frozenset(
    {
        "pit",
        "box",
        "fuel",
        "gap",
        "copy",
        "clear",
        "weather",
        "damage",
        "tyres",
        "tires",
        "strategy",
        "position",
        "undercut",
        "overcut",
    }
)


def _fold(text: str) -> str:
    return " ".join(re.sub(r"\s+", " ", str(text or "").strip().lower()).split())


def real_word_count(text: str) -> int:
    out = 0
    for w in _fold(text).split():
        core = re.sub(r"[^\w]+", "", w, flags=re.UNICODE)
        if not core:
            continue
        if core in _SHORT_RADIO_OK:
            out += 2
            continue
        if len(core) > 1 or core.isdigit():
            out += 1
    return out


def is_whisper_prompt_leak(text: str) -> bool:
    q = _fold(text)
    if len(q) > 80 and _WHISPER_LEAK.search(q):
        return True
    if "box, pit" in q or "pit, box" in q:
        return True
    return False


def gate_playful_line() -> str:
    return _PLAYFUL[int(time.time()) % len(_PLAYFUL)]


def is_gate_response_intent(intent: str) -> bool:
    return intent == _GATE_INTENT


def _rate_limited_playful(session_key: str) -> str:
    """Spoken line if allowed; empty string when rate-limited (still gated, no audio)."""
    now = time.time()
    if now - _last_gate_ts.get(session_key, 0.0) < _GATE_COOLDOWN_S:
        return ""
    _last_gate_ts[session_key] = now
    return gate_playful_line()


def evaluate_transcript_gate(
    question: str,
    *,
    session_uid: Any = None,
    live_lap: Any = None,
) -> str | None:
    """Return spoken line when gated (may be '' for silent gate). None means pass through."""
    raw = str(question or "").strip()
    key = str(session_uid or "default")
    short_ok = {
        "why",
        "why?",
        "perche",
        "perché",
        "perche?",
        "perché?",
        "him",
        "her",
        "lui",
        "lei",
        "mine",
        "with who",
        "with whom",
    }
    if re.fullmatch(r"why\??", _fold(raw)) or _fold(raw) in short_ok:
        return None
    from telemetry.voice_talkback.proposal_pending import (
        get_pending,
        passes_transcript_gate_always,
        passes_transcript_gate_with_pending,
    )

    if passes_transcript_gate_always(raw):
        return None
    pending = get_pending(session_uid)
    if pending and passes_transcript_gate_with_pending(raw):
        return None
    if not raw or real_word_count(raw) < 2:
        return _rate_limited_playful(key)
    if is_whisper_prompt_leak(raw):
        return ""
    norm = _fold(raw)
    lap_key = str(live_lap or "lap")
    counts = _question_counts.setdefault(key, {})
    if counts.get(f"last:{lap_key}") == norm:
        counts[f"repeat:{lap_key}"] = int(counts.get(f"repeat:{lap_key}") or 0) + 1
        if counts[f"repeat:{lap_key}"] >= 3:
            now = time.time()
            locked_at = float(counts.get(f"repeat_locked_at:{lap_key}") or 0.0)
            if locked_at <= 0.0:
                counts[f"repeat_locked_at:{lap_key}"] = now
                return _rate_limited_playful(key)
            if now - locked_at < _REPEAT_EXPIRE_S:
                return _rate_limited_playful(key)
            counts[f"repeat:{lap_key}"] = 0
            counts[f"repeat_locked_at:{lap_key}"] = 0.0
            counts.pop(f"last:{lap_key}", None)
    else:
        counts[f"repeat:{lap_key}"] = 0
        counts[f"repeat_locked_at:{lap_key}"] = 0.0
    counts[f"last:{lap_key}"] = norm
    return None


def reset_gate_state() -> None:
    """Clear repeat / rate-limit state (unit tests)."""
    _last_gate_ts.clear()
    _question_counts.clear()


def gate_understanding_if_needed(question: str, *, session_uid: Any = None, live_lap: Any = None):
    from telemetry.voice_talkback.understand import Understanding

    line = evaluate_transcript_gate(question, session_uid=session_uid, live_lap=live_lap)
    if line is not None:
        return Understanding(_GATE_INTENT)
    return None