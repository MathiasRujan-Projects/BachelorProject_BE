"""Suppress P6 on-air speech that would duplicate V1 radio or interrupt talkback."""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from telemetry.live_message_feed import live_messages_path, read_live_messages
from telemetry.radio_delivery import message_age_s

_V1_PLANNERS = frozenset({"rules", "gpt", "phase9", ""})
_TALKBACK_KINDS = frozenset({"talkback", "talkback_ack"})
_DEFAULT_COOLDOWN_S = 45.0
_DEFAULT_V1_WINDOW_S = 120.0

_PIT_CALL_MARKERS = re.compile(r"\b(box|pit this lap|pit now|stay out|stop confirmed)\b", re.I)


def _env_float(name: str, default: float) -> float:
    import os

    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return max(0.0, float(raw))
    except ValueError:
        return default


def detector_cooldown_s() -> float:
    return _env_float("F1_ENGINEER_V2_P6_COOLDOWN_S", _DEFAULT_COOLDOWN_S)


def v1_dedupe_window_s() -> float:
    return _env_float("F1_ENGINEER_V2_P6_V1_DEDUPE_S", _DEFAULT_V1_WINDOW_S)


def _parse_emitted(message: Mapping[str, Any]) -> datetime:
    raw = str(message.get("emitted_utc") or "").replace(" UTC", "Z").replace(" ", "T")
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc)


def _talkback_blocking_feed(data: Mapping[str, Any]) -> bool:
    now = datetime.now(timezone.utc)
    for row in reversed(data.get("messages") or []):
        if not isinstance(row, dict):
            continue
        if str(row.get("kind") or "") not in _TALKBACK_KINDS:
            continue
        playback = str(row.get("playback") or "").lower()
        if playback in {"", "queued", "playing"}:
            if message_age_s(row, now) <= 180.0:
                return True
        if playback == "played" and message_age_s(row, now) <= 3.0:
            return True
    return False


def talkback_blocking(feed: Optional[dict[str, Any]] = None) -> bool:
    """True when a talkback answer is still queued or playing."""
    if feed is not None:
        return _talkback_blocking_feed(feed)
    from telemetry.voice_talkback.audio_bus import _locked

    path = live_messages_path()

    def action() -> bool:
        return _talkback_blocking_feed(read_live_messages(path))

    return _locked(path, action)


def _v1_recent_overlap_feed(
    data: Mapping[str, Any],
    *,
    text: str,
    detector_id: str,
    session_uid: Optional[str],
) -> Optional[str]:
    now = datetime.now(timezone.utc)
    window = v1_dedupe_window_s()
    normalized = " ".join(str(text or "").split()).lower()
    tokens = {word for word in normalized.split() if len(word) > 3}
    for row in reversed(data.get("messages") or []):
        if not isinstance(row, dict):
            continue
        if session_uid and str(row.get("session_uid") or "") not in ("", str(session_uid)):
            continue
        if message_age_s(row, now) > window:
            continue
        planner = str(row.get("planner") or row.get("context", {}).get("planner") or "")
        if str(row.get("kind") or "") == "lap_radio" and planner in _V1_PLANNERS:
            ctx = row.get("context") if isinstance(row.get("context"), dict) else {}
            if ctx.get("p6_detector"):
                continue
            prior = " ".join(str(row.get("text") or row.get("radio_line") or "").split()).lower()
            if detector_id == "unannounced_stop":
                if any(
                    marker in prior
                    for marker in (
                        "stop confirmed",
                        "new plan after your stop",
                        "pit this lap",
                        "box this lap",
                        "box now",
                        "pit now",
                    )
                ):
                    return "v1_stop_announced"
            if detector_id == "sim_alternative_loss":
                if any(marker in prior for marker in ("alternative", "undercut", "pit stop", "pit strategy")):
                    return "v1_sim_overlap"
                overlap = tokens & {w for w in prior.split() if len(w) > 3}
                if len(overlap) >= 3:
                    return "v1_wording_overlap"
    return None


def v1_recent_overlap(
    text: str,
    *,
    detector_id: str,
    session_uid: Optional[str],
    feed: Optional[dict[str, Any]] = None,
) -> Optional[str]:
    """If V1 already covered this topic recently, return a dedupe reason."""
    if feed is not None:
        return _v1_recent_overlap_feed(feed, text=text, detector_id=detector_id, session_uid=session_uid)
    from telemetry.voice_talkback.audio_bus import _locked

    path = live_messages_path()

    def action() -> Optional[str]:
        return _v1_recent_overlap_feed(
            read_live_messages(path),
            text=text,
            detector_id=detector_id,
            session_uid=session_uid,
        )

    return _locked(path, action)


class P6RateLimiter:
    """Per-detector cooldown for on-air proactive lines."""

    def __init__(self) -> None:
        self._last: dict[str, float] = {}

    def blocked(self, detector_id: str) -> bool:
        ident = str(detector_id or "").strip()
        if not ident:
            return True
        last = self._last.get(ident)
        if last is None:
            return False
        return (time.monotonic() - last) < detector_cooldown_s()

    def note(self, detector_id: str) -> None:
        ident = str(detector_id or "").strip()
        if ident:
            self._last[ident] = time.monotonic()


def reject_pit_instruction(text: str) -> bool:
    """Reject lines that sound like a new pit call (Phase 5 owns BOX/STAY OUT)."""
    return bool(_PIT_CALL_MARKERS.search(str(text or "")))


__all__ = [
    "P6RateLimiter",
    "detector_cooldown_s",
    "reject_pit_instruction",
    "talkback_blocking",
    "v1_dedupe_window_s",
    "v1_recent_overlap",
]