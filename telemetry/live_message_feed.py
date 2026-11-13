"""JSON feed of Live Race Engineer messages for the Classic live UI.

The engineer process writes; FastAPI only reads. No new DB table.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from telemetry.lap_builder import find_backend_dir

KEEP_MESSAGES = 40


def live_messages_path() -> Path:
    return find_backend_dir() / "models" / "phase4" / "live_messages.json"


def empty_feed() -> dict[str, Any]:
    return {
        "updated_utc": None,
        "session_uid": None,
        "vehicle_idx": None,
        "messages": [],
    }


def clear_live_messages(path: Optional[Path] = None) -> Path:
    """Wipe the UI feed. Called when Live Race Engineer starts."""
    target = path or live_messages_path()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    payload = empty_feed()
    payload["updated_utc"] = now
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2, ensure_ascii=True), encoding="utf-8")
    return target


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
) -> Path:
    target = path or live_messages_path()
    feed = read_live_messages(target)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    entry = {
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
        "event_id": event_id or uuid.uuid4().hex,
        "source": source or "automatic",
        "playback": playback or ("queued" if speak is not False else "shown"),
        "turn_id": turn_id,
        "priority": priority,
        "dynamic": bool(dynamic),
    }
    if context:
        entry["context"] = context
    if clips:
        # Recorded radio lines that say this call (see telemetry.radio_clips).
        entry["clips"] = clips
    if planner:
        entry["planner"] = planner  # "gpt" chose the lines, "rules" is the fallback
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
    if event_id and any(m.get("event_id") == event_id for m in messages):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(feed, indent=2, ensure_ascii=True), encoding="utf-8")
        return target
    from telemetry.voice_talkback.audio_bus import logical_key

    entry["logical_key"] = logical_key(entry)
    if (entry.get("source") or "automatic") == "automatic" and any(
        m.get("logical_key") == entry["logical_key"] for m in messages
    ):
        return target
    messages.append(entry)
    payload = {
        "updated_utc": now,
        "session_uid": feed.get("session_uid") if session_uid is None else str(session_uid),
        "vehicle_idx": vehicle_idx,
        "messages": messages[-keep:],
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2, ensure_ascii=True), encoding="utf-8")
    return target


def update_playback(event_id: str, playback: str, path: Optional[Path] = None) -> bool:
    target = path or live_messages_path()
    feed = read_live_messages(target)
    found = False
    for message in feed.get("messages") or []:
        if isinstance(message, dict) and message.get("event_id") == event_id:
            message["playback"] = playback
            found = True
    if not found:
        return False
    feed["updated_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(feed, indent=2, ensure_ascii=True), encoding="utf-8")
    return True
