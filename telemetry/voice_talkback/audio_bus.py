"""One playback owner for the browser radio and the voice process.

A player that has not been granted the current generation must not start.
A higher priority replaces the owner. The previous owner sees the new
generation and stops. Claims expire so a crashed player cannot hold the radio.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from telemetry.lap_builder import find_backend_dir

CRITICAL = 40
URGENT = 30
CUE = 25
TALKBACK = 20
COMMENTARY = 15
INFO = 10


def bus_path() -> Path:
    return find_backend_dir() / "logs" / "voice_talkback" / "audio_owner.json"


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _live(data: dict[str, Any], now: float) -> bool:
    try:
        return float(data.get("until") or 0) > now and bool(data.get("owner"))
    except (TypeError, ValueError):
        return False


def _locked(path: Path, action):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with open(lock_path, "a+b") as handle:
        if handle.seek(0, 2) == 0:
            handle.write(b" ")
            handle.flush()
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        try:
            return action()
        finally:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def claim(owner: str, priority: int, seconds: float, *, path: Optional[Path] = None) -> dict[str, Any]:
    target = path or bus_path()

    def action() -> dict[str, Any]:
        now = time.time()
        current = _read(target)
        active = _live(current, now)
        current_priority = int(current.get("priority") or 0) if active else -1
        # Equal priority must not steal the output. Two players at the same
        # level were starting the same call about half a second apart.
        if active and int(priority) <= current_priority:
            return {
                "granted": False,
                "generation": current.get("generation"),
                "owner": current.get("owner"),
                "priority": current_priority,
            }
        generation = uuid.uuid4().hex
        payload = {
            "owner": owner,
            "priority": int(priority),
            "generation": generation,
            "until": now + max(0.2, float(seconds)),
        }
        target.write_text(json.dumps(payload), encoding="utf-8")
        return {
            "granted": True,
            "generation": generation,
            "preempted": active,
            "owner": owner,
            "priority": int(priority),
        }

    return _locked(target, action)


def release(owner: str, generation: str, *, path: Optional[Path] = None) -> None:
    target = path or bus_path()

    def action() -> None:
        current = _read(target)
        if current.get("owner") == owner and current.get("generation") == generation:
            target.write_text("{}", encoding="utf-8")

    _locked(target, action)


def still_owner(owner: str, generation: str, *, path: Optional[Path] = None) -> bool:
    current = _read(path or bus_path())
    return _live(current, time.time()) and current.get("owner") == owner and current.get("generation") == generation


def claims_path() -> Path:
    return bus_path().with_name("playback_claims.json")


def audit_path() -> Path:
    return bus_path().with_name("playback.jsonl")


def logical_key(message: dict[str, Any]) -> str:
    """Identity of one radio line. A second publication of the same line is the same call."""
    raw = "|".join(
        [
            str(message.get("session_uid") or ""),
            str(message.get("lap_number") if message.get("lap_number") is not None else ""),
            str(message.get("kind") or ""),
            str(message.get("action") or ""),
            " ".join(str(message.get("text") or "").split()),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _claims(path: Path) -> dict[str, Any]:
    data = _read(path)
    if not isinstance(data.get("events"), dict):
        data["events"] = {}
    if not isinstance(data.get("logical"), dict):
        data["logical"] = {}
    return data


def _audit(record: dict[str, Any], folder: Path) -> None:
    target = folder / "playback.jsonl"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    except OSError:
        return


def claim_event(
    event_id: str,
    logical: str,
    owner: str,
    *,
    producer: str = "",
    renderer: str = "",
    repeat: bool = False,
    path: Optional[Path] = None,
) -> dict[str, Any]:
    """First player for an event wins. A replay requires an explicit repeat."""
    target = path or claims_path()
    ident = str(event_id or "").strip()
    if not ident:
        return {"granted": False, "reason": "missing_event"}

    def action() -> dict[str, Any]:
        now = time.time()
        data = _claims(target)
        events = data["events"]
        logicals = data["logical"]
        current = events.get(ident) if isinstance(events.get(ident), dict) else None
        if current and not repeat:
            age = now - float(current.get("at") or now)
            stale_claim = current.get("state") == "claimed" and age > 30
            if current.get("state") in ("claimed", "playing", "played") and not stale_claim:
                return {"granted": False, "reason": "duplicate_event", "state": current.get("state"), "owner": current.get("owner")}
        other = logicals.get(logical) if logical else None
        if other and other != ident and not repeat:
            previous = events.get(other) if isinstance(events.get(other), dict) else {}
            age = now - float(previous.get("at") or now)
            stale_claim = previous.get("state") == "claimed" and age > 30
            if previous.get("state") in ("claimed", "playing", "played") and not stale_claim:
                return {"granted": False, "reason": "duplicate_logical", "event_id": other, "state": previous.get("state")}
        events[ident] = {
            "logical": logical,
            "owner": owner,
            "state": "claimed",
            "at": now,
            "producer": producer,
            "renderer": renderer,
        }
        if logical:
            logicals[logical] = ident
        fresh = {key: value for key, value in events.items() if now - float(value.get("at") or now) < 6 * 3600}
        if len(fresh) > 500:
            ordered = sorted(fresh.items(), key=lambda item: float(item[1].get("at") or 0))
            fresh = dict(ordered[-500:])
        data["events"] = fresh
        data["logical"] = {key: value for key, value in logicals.items() if value in fresh}
        target.write_text(json.dumps(data), encoding="utf-8")
        _audit({"utc": now, "event_id": ident, "logical": logical, "owner": owner, "producer": producer, "renderer": renderer, "state": "claimed"}, target.parent)
        return {"granted": True, "event_id": ident, "state": "claimed"}

    return _locked(target, action)


def finish_event(
    event_id: str,
    state: str,
    *,
    owner: str = "",
    renderer: str = "",
    path: Optional[Path] = None,
) -> dict[str, Any]:
    target = path or claims_path()
    ident = str(event_id or "").strip()
    if not ident:
        return {"ok": False}

    def action() -> dict[str, Any]:
        data = _claims(target)
        current = data["events"].get(ident)
        if not isinstance(current, dict):
            return {"ok": False}
        if owner and current.get("owner") not in (owner, "", None):
            return {"ok": False, "reason": "different_owner"}
        current["state"] = state
        current["finished_at"] = time.time()
        if renderer:
            current["renderer"] = renderer
        target.write_text(json.dumps(data), encoding="utf-8")
        _audit(
            {
                "utc": current["finished_at"],
                "event_id": ident,
                "owner": current.get("owner"),
                "producer": current.get("producer"),
                "renderer": current.get("renderer"),
                "state": state,
            },
            target.parent,
        )
        return {"ok": True, "state": state}

    return _locked(target, action)


def snapshot(*, path: Optional[Path] = None) -> dict[str, Any]:
    current = _read(path or bus_path())
    if not _live(current, time.time()):
        return {"owner": None, "priority": None, "generation": None}
    return {"owner": current.get("owner"), "priority": current.get("priority"), "generation": current.get("generation")}
