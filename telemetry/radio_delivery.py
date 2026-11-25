"""Stable ids and a delivery log for one radio event.

Producers can publish the same call twice a fraction of a second apart
(lap radio and the in-lap damage pulse, or two players). Those share one
id and one feed row. An id that already played is not played again.
The log records generated, queued, started, completed and failed.

The operating-system voice is never a fallback. Dynamic speech is allowed
only for the ElevenLabs voice that recorded the clip library.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

logger = logging.getLogger("telemetry.radio_delivery")

# Two publications of one call this close are one event. A later genuine
# repeat (including the same call after a flashback) is a new event.
DEDUPE_WINDOW_S = 3.0
# A crashed player must not hold the speakers longer than one transmission.
MAX_HOLD_S = 90.0

# Recorded lines that say the call itself. A missing extra must not drop these,
# and they are not replaced by a different voice.
AUTHORITATIVE_MESSAGES = frozenset(
    {
        "PIT_002",  # Box this lap. Box, box.
        "PIT_003",  # Stay out. Stay out.
        "FLAG_002",  # Safety car deployed.
        "FLAG_003",  # Virtual safety car.
        "FLAG_004",  # Safety car ending.
        "FLAG_005",  # Green flag.
        "FLAG_006",  # Red flag.
        "CAR_005",  # Significant damage. Box, box.
        "FUEL_007",  # Fuel is critical.
        "TYRE_008",  # Tyre life is critical.
    }
)

# Voice the shipped clip library was recorded with. Used when the pack
# metadata cannot be read. Not a secret.
_LIBRARY_VOICE_FALLBACK = "VsQmyFHffusQDewmHB5v"
_VOICE_RE = re.compile(r"^[A-Za-z0-9]{16,40}$")
_LOG: contextvars.ContextVar[Optional[Path]] = contextvars.ContextVar("radio_delivery_log", default=None)


def system_tts_allowed() -> bool:
    """Race radio does not speak with pyttsx3, SAPI, or the browser voice."""
    return False


def clip_signature(clips: Any) -> str:
    if not isinstance(clips, list):
        return ""
    parts: list[str] = []
    for item in clips:
        if not isinstance(item, dict):
            continue
        if item.get("message"):
            parts.append("m:" + str(item["message"]))
            continue
        if item.get("template"):
            values = item.get("values") if isinstance(item.get("values"), dict) else {}
            try:
                blob = json.dumps(values, sort_keys=True, default=str)
            except TypeError:
                blob = ""
            parts.append("t:" + str(item["template"]) + ":" + blob)
    return ",".join(parts)


def _has_authoritative_clips(clips: Any) -> bool:
    if not isinstance(clips, list):
        return False
    return any(isinstance(item, dict) and str(item.get("message") or "") in AUTHORITATIVE_MESSAGES for item in clips)


def authoritative_plan(plan: Any) -> list[dict[str, str]]:
    """The critical recorded lines inside a plan, in order, without extras."""
    if not isinstance(plan, list):
        return []
    kept: list[dict[str, str]] = []
    for item in plan:
        if not isinstance(item, dict):
            continue
        message = str(item.get("message") or "")
        if message in AUTHORITATIVE_MESSAGES:
            kept.append({"message": message})
    return kept


def delivery_key(message: dict[str, Any]) -> str:
    """Identity of one call, ignoring a rephrase and a second kind for the same code.

    Player claims still use ``logical_key`` (wording included) so the browser
    and the talkback process agree from the fields both of them have.
    """
    ctx = message.get("context") if isinstance(message.get("context"), dict) else {}
    code = str(ctx.get("radio_code") or message.get("radio_code") or "")
    signature = clip_signature(message.get("clips"))
    identified = bool(code) or _has_authoritative_clips(message.get("clips"))
    if identified:
        stop_token = ""
        if code == "strategy:new_plan":
            stop_token = str(ctx.get("stint_compound") or ctx.get("stop_lap") or "")
        raw = "|".join(
            [
                str(message.get("session_uid") or ""),
                str(message.get("lap_number") if message.get("lap_number") is not None else ""),
                str(message.get("action") or ""),
                code,
                stop_token,
                signature,
            ]
        )
    else:
        from telemetry.voice_talkback.audio_bus import logical_key

        raw = "text|" + logical_key(message)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def stable_event_id(message: dict[str, Any], now: Optional[float] = None) -> str:
    """Same call inside one dedupe window -> same id. The next window is a new id."""
    moment = time.time() if now is None else float(now)
    bucket = int(moment // DEDUPE_WINDOW_S)
    raw = delivery_key(message) + "|" + str(bucket)
    return "evt_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def message_age_s(message: dict[str, Any], now: Optional[datetime] = None) -> float:
    """Age of a feed row. Unparseable stamps count as just published."""
    current = now or datetime.now(timezone.utc)
    raw = str(message.get("emitted_utc") or "")
    try:
        stamp = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
    except ValueError:
        return 0.0
    return max(0.0, (current - stamp).total_seconds())


def playback_priority(message: dict[str, Any]) -> int:
    """BOX, race control and damage outrank commentary. Matches the audio bus scale."""
    if not isinstance(message, dict):
        return 15
    kind = str(message.get("kind") or "")
    action = str(message.get("action") or "").upper()
    ctx = message.get("context") if isinstance(message.get("context"), dict) else {}
    code = str(ctx.get("radio_code") or message.get("radio_code") or "")
    try:
        importance = int(message.get("importance") or 0)
    except (TypeError, ValueError):
        importance = 0
    urgent_code = code in {"box", "tyres_limit", "fuel_critical"} or code.startswith(("repair:", "track:"))
    if action == "BOX" or kind in {"damage", "track"} or urgent_code or importance >= 5:
        return 40
    if importance >= 4:
        return 30
    return 15


def library_voice_id() -> str:
    """ElevenLabs voice the recorded engineer lines were made with."""
    override = (os.getenv("F1_ENGINEER_VOICE_ID") or "").strip()
    if override:
        return override
    try:
        from telemetry.lap_builder import find_backend_dir

        path = (
            find_backend_dir()
            / "models"
            / "phase9"
            / "voice_talkback_v1"
            / "pack"
            / "metadata"
            / "phase9_radio.json"
        )
        data = json.loads(path.read_text(encoding="utf-8"))
        voice = str(data.get("voice_id") or "").strip()
        if voice:
            return voice
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        pass
    return _LIBRARY_VOICE_FALLBACK


def voice_decision() -> dict[str, Any]:
    """Whether dynamic speech may run. A different voice is not a substitute."""
    configured = (os.getenv("ELEVENLABS_VOICE_ID") or "").strip()
    library = library_voice_id()
    key_set = bool((os.getenv("ELEVENLABS_API_KEY") or "").strip())
    base = {"library_voice_id": library, "voice_id": None, "allow_tts": False}
    if not configured or not key_set:
        return {**base, "reason": "voice_unconfigured"}
    if _VOICE_RE.fullmatch(configured) is None:
        return {**base, "reason": "voice_invalid"}
    if library and configured != library:
        return {**base, "reason": "voice_mismatch"}
    return {**base, "allow_tts": True, "voice_id": configured, "reason": "ok"}


def _default_log() -> Path:
    from telemetry.lap_builder import find_backend_dir

    return find_backend_dir() / "logs" / "voice_talkback" / "radio_delivery.jsonl"


@contextmanager
def delivery_log_to(path: Optional[Path]) -> Iterator[Optional[Path]]:
    token = _LOG.set(path)
    try:
        yield path
    finally:
        _LOG.reset(token)


def log_delivery(state: str, event_id: str, *, path: Optional[Path] = None, **fields: Any) -> None:
    """Append one delivery record. Never raises. Does not record secrets."""
    record: dict[str, Any] = {
        "utc": time.time(),
        "state": str(state or ""),
        "event_id": str(event_id or ""),
    }
    for key, value in fields.items():
        if key.lower() in {"api_key", "authorization", "xi-api-key", "key"}:
            continue
        record[key] = value
    logger.info("radio %s id=%s", record["state"], record["event_id"])
    target = path if path is not None else _LOG.get()
    if target is None:
        try:
            target = _default_log()
        except Exception:
            return
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str) + "\n")
    except OSError:
        return
