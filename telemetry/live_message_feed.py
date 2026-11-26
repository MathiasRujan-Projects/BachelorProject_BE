"""JSON feed of Live Race Engineer messages for the Classic live UI.

The engineer process writes; FastAPI only reads. No new DB table.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from telemetry.lap_builder import find_backend_dir

logger = logging.getLogger("telemetry.live_message_feed")

KEEP_MESSAGES = 40
DEFAULT_FEED_POLL_MS = 250


def live_messages_path() -> Path:
    return find_backend_dir() / "models" / "phase4" / "live_messages.json"


def feed_poll_interval_ms() -> int:
    raw = (os.getenv("F1_RADIO_FEED_POLL_MS") or "").strip()
    if raw:
        try:
            return max(100, min(2000, int(float(raw))))
        except (TypeError, ValueError):
            pass
    return DEFAULT_FEED_POLL_MS


def empty_feed() -> dict[str, Any]:
    return {
        "updated_utc": None,
        "session_uid": None,
        "vehicle_idx": None,
        "messages": [],
        "poll_interval_ms": feed_poll_interval_ms(),
    }


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(payload, indent=2, ensure_ascii=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(blob, encoding="utf-8")
    tmp.replace(path)


def _locked_feed(path: Path, action):
    from telemetry.voice_talkback.audio_bus import _locked

    try:
        return _locked(path, action)
    except OSError:
        logger.exception("radio feed lock failed")
        return action()


def clear_live_messages(path: Optional[Path] = None) -> Path:
    """Wipe the UI feed. Called when Live Race Engineer starts."""
    target = path or live_messages_path()

    def action() -> Path:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        payload = empty_feed()
        payload["updated_utc"] = now
        _atomic_write(target, payload)
        return target

    return _locked_feed(target, action)


def read_live_messages(path: Optional[Path] = None) -> dict[str, Any]:
    target = path or live_messages_path()
    if not target.exists():
        return empty_feed()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty_feed()
    if not isinstance(data, dict):
        return empty_feed()
    msgs = data.get("messages")
    if not isinstance(msgs, list):
        data["messages"] = []
    return data


def publish_live_message(
    *,
    lap_number: int,
    text: str,
    action: Optional[str] = None,
    confidence: Optional[float] = None,
    session_uid: Any = None,
    vehicle_idx: Any = None,
    live_lap: Optional[int] = None,
    kind: Optional[str] = None,
    replace_kind: bool = False,
    path: Optional[Path] = None,
    keep: int = KEEP_MESSAGES,
    importance: Optional[int] = None,
    speak: Optional[bool] = None,
    lines: Optional[list[dict[str, Any]]] = None,
    clips: Optional[list[dict[str, Any]]] = None,
    planner: Optional[str] = None,
    event_id: Optional[str] = None,
    source: Optional[str] = None,
    playback: Optional[str] = None,
    turn_id: Optional[str] = None,
    priority: Optional[int] = None,
    context: Optional[dict[str, Any]] = None,
    dynamic: bool = False,
) -> tuple[Path, bool]:
    target = path or live_messages_path()
    appended = False

    def write_message() -> Path:
        nonlocal appended
        feed = read_live_messages(target)
        now_dt = datetime.now(timezone.utc)
        now = now_dt.strftime("%Y-%m-%d %H:%M:%S UTC")
        entry: dict[str, Any] = {
            "emitted_utc": now,
            "lap_number": int(lap_number),
            "live_lap": int(live_lap) if live_lap is not None else int(lap_number) + 1,
            "action": action,
            "confidence": confidence,
            "kind": kind,
            "text": text,
            "importance": importance,
            "speak": True if speak is None else bool(speak),
            "lines": lines or [{"who": "engineer", "text": text}],
            "source": source or "automatic",
            "playback": playback or ("queued" if speak is not False else "shown"),
            "turn_id": turn_id,
            "dynamic": bool(dynamic),
        }
        if context:
            entry["context"] = context
        if clips:
            # Recorded radio lines that say this call (see telemetry.radio_clips).
            entry["clips"] = clips
        if planner:
            entry["planner"] = planner  # "gpt" chose the lines, "rules" is the fallback
        from telemetry.radio_delivery import (
            DEDUPE_WINDOW_S,
            delivery_key,
            log_delivery,
            message_age_s,
            playback_priority,
            stable_event_id,
        )
        from telemetry.voice_talkback.audio_bus import logical_key

        ctx_lk = (context or {}).get("logical_key") if isinstance(context, dict) else None
        entry["logical_key"] = str(ctx_lk) if ctx_lk else logical_key(entry)
        entry["delivery_key"] = delivery_key(entry)
        entry["priority"] = playback_priority(entry) if priority is None else priority
        supplied_id = bool(event_id)
        entry["event_id"] = event_id or stable_event_id(entry)
        messages = [m for m in (feed.get("messages") or []) if isinstance(m, dict)]
        # A new race starts a new feed: calls from the previous session are not this race's radio.
        if session_uid is not None and feed.get("session_uid") not in (None, str(session_uid)):
            messages = []
        if replace_kind and kind:
            messages = [
                m
                for m in messages
                if m.get("kind") != kind
                and not (kind == "in_lap" and "(in-lap" in str(m.get("text") or ""))
            ]
        same_id = [m for m in messages if m.get("event_id") == entry["event_id"]]
        if same_id and (supplied_id or message_age_s(same_id[-1], now_dt) <= DEDUPE_WINDOW_S):
            log_delivery("duplicate", str(entry["event_id"]), reason="repeat_event")
            _atomic_write(target, feed)
            return target
        if same_id:
            # The time bucket wrapped onto an older row. This is a new occurrence.
            entry["event_id"] = entry["event_id"] + ":" + hashlib.sha256(now.encode("utf-8")).hexdigest()[:8]
        # Lap-radio dedup stays. A driver question, its holding line, and a
        # separate safety-car / VSC / red-flag row stay even when the words
        # match. Only a second publish of the same event id is a replay.
        separate_event = str(kind or "") in {"talkback", "talkback_ack", "track"}
        automatic = (entry.get("source") or "automatic") == "automatic" and not separate_event
        if automatic and any(m.get("logical_key") == entry["logical_key"] for m in messages):
            prior = next(m for m in reversed(messages) if m.get("logical_key") == entry["logical_key"])
            log_delivery("duplicate", str(prior.get("event_id") or entry["event_id"]), reason="repeat_wording")
            return target
        if automatic and any(
            delivery_key(m) == entry["delivery_key"] and message_age_s(m, now_dt) <= DEDUPE_WINDOW_S for m in messages
        ):
            prior = next(m for m in reversed(messages) if delivery_key(m) == entry["delivery_key"])
            log_delivery("duplicate", str(prior.get("event_id") or entry["event_id"]), reason="repeat_call")
            return target
        messages.append(entry)
        appended = True
        try:
            from telemetry.userdb.hooks import on_live_message_published

            on_live_message_published(
                dict(entry),
                session_uid=session_uid if session_uid is not None else feed.get("session_uid"),
                strategy=(kind == "strategy"),
            )
        except Exception:
            logger.debug("userdb live message hook skipped", exc_info=True)
        payload = {
            "updated_utc": now,
            "session_uid": feed.get("session_uid") if session_uid is None else str(session_uid),
            "vehicle_idx": vehicle_idx,
            "messages": messages[-keep:],
        }
        _atomic_write(target, payload)
        log_delivery(
            "generated",
            str(entry["event_id"]),
            kind=kind,
            code=(context or {}).get("radio_code") if isinstance(context, dict) else None,
        )
        if entry["speak"] and entry["playback"] == "queued":
            log_delivery("queued", str(entry["event_id"]), priority=entry.get("priority"))
        return target

    result = _locked_feed(target, write_message)
    return result, appended


def update_playback(event_id: str, playback: str, path: Optional[Path] = None) -> bool:
    target = path or live_messages_path()

    def action() -> bool:
        feed = read_live_messages(target)
        found = False
        for message in feed.get("messages") or []:
            if isinstance(message, dict) and message.get("event_id") == event_id:
                message["playback"] = playback
                if playback in ("interrupted", "skipped"):
                    message["speak"] = False
                found = True
        if not found:
            return False
        feed["updated_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        _atomic_write(target, feed)
        from telemetry.radio_delivery import log_delivery

        mapped = {"playing": "started", "played": "completed", "failed": "failed"}.get(playback)
        if mapped:
            log_delivery(mapped, event_id, playback=playback, via="feed")
        elif playback in {"skipped", "interrupted"}:
            kind = ""
            code = ""
            for message in feed.get("messages") or []:
                if isinstance(message, dict) and message.get("event_id") == event_id:
                    kind = str(message.get("kind") or "")
                    ctx = message.get("context") if isinstance(message.get("context"), dict) else {}
                    code = str(ctx.get("holding_ack_clip_id") or ctx.get("radio_code") or "")
                    break
            log_delivery(
                "dropped",
                event_id,
                playback=playback,
                via="feed",
                kind=kind or None,
                code=code or None,
            )
        return True

    return _locked_feed(target, action)
