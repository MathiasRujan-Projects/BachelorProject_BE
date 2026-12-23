"""Shared follow-up memory for typed and spoken questions."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from telemetry.lap_builder import find_backend_dir
from telemetry.voice_talkback.context import uid_key
from telemetry.voice_talkback.understand import Understanding


def dialogue_path() -> Path:
    return find_backend_dir() / "logs" / "voice_talkback" / "dialogue.json"


def load_dialogue(session_uid: object, *, path: Optional[Path] = None) -> Optional[Understanding]:
    target = path or dialogue_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if uid_key(data.get("session_uid")) != uid_key(session_uid):
        return None
    return Understanding(
        str(data.get("intent") or "UNKNOWN_INTENT"),
        lap=data.get("lap"),
        compound=data.get("compound"),
        follow_up=bool(data.get("follow_up")),
        source=str(data.get("source") or "rules"),
        pit_now=bool(data.get("pit_now")),
        extend_laps=data.get("extend_laps"),
        two_stop=bool(data.get("two_stop")),
    )


def save_dialogue(
    session_uid: object,
    item: Optional[Understanding],
    *,
    path: Optional[Path] = None,
    turn_id: Optional[str] = None,
) -> None:
    target = path or dialogue_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    if item is None:
        target.write_text("{}", encoding="utf-8")
        return
    payload = {
        "session_uid": None if session_uid is None else str(session_uid),
        "intent": item.intent,
        "lap": item.lap,
        "compound": item.compound,
        "follow_up": item.follow_up,
        "source": item.source,
        "pit_now": item.pit_now,
        "extend_laps": item.extend_laps,
        "two_stop": item.two_stop,
    }
    if turn_id:
        payload["turn_id"] = str(turn_id)
    target.write_text(json.dumps(payload), encoding="utf-8")
