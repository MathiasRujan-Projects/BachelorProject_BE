"""One playback owner for the browser radio and the voice process.

A player that has not been granted the current generation must not start.
A higher priority replaces the owner. The previous owner sees the new
generation and stops. Claims expire so a crashed player cannot hold the radio.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from telemetry.lap_builder import find_backend_dir
from telemetry.radio_delivery import MAX_HOLD_S, log_delivery

logger = logging.getLogger("telemetry.voice_talkback.audio_bus")

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()

CRITICAL = 40
URGENT = 30
CUE = 25
TALKBACK = 20

CLAIM_STUCK_EXPIRE_S = 8.0
SYSTEM_EVENT_OWNERS = frozenset({"talkback", "engineer_v2"})


def is_system_event_owner(owner: str) -> bool:
    return str(owner or "") in SYSTEM_EVENT_OWNERS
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
        until = float(data.get("until") or 0)
    except (TypeError, ValueError):
        return False
    # A claim written far ahead (bad duration, crashed writer) must not
    # silence every later message.
    if until > now + MAX_HOLD_S:
        return False
    return until > now and bool(data.get("owner"))


def _thread_lock(path: Path) -> threading.Lock:
    key = str(path)
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
        return lock


def _file_lock(handle) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _file_unlock(handle) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _locked(path: Path, action):
    """One writer at a time, across threads and processes.

    msvcrt locks are per process, so two threads in the API could both pass
    and start the same call. The threading lock closes that gap. POSIX uses
    flock so the browser process and the voice process cannot both win.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with _thread_lock(lock_path):
        with open(lock_path, "a+b") as handle:
            if handle.seek(0, 2) == 0:
                handle.write(b" ")
                handle.flush()
            _file_lock(handle)
            try:
                return action()
            finally:
                _file_unlock(handle)


def _hold_seconds(seconds: float) -> float:
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return 0.2
    if value != value or value < 0 or value == float("inf"):
        return 0.2
    return min(MAX_HOLD_S, max(0.2, value))


def claim(owner: str, priority: int, seconds: float, *, path: Optional[Path] = None) -> dict[str, Any]:
    target = path or bus_path()
    hold = _hold_seconds(seconds)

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
                "reason": "busy",
            }
        generation = uuid.uuid4().hex
        payload = {
            "owner": owner,
            "priority": int(priority),
            "generation": generation,
            "until": now + hold,
        }
        target.write_text(json.dumps(payload), encoding="utf-8")
        return {
            "granted": True,
            "generation": generation,
            "preempted": active,
            "owner": owner,
            "priority": int(priority),
        }

    try:
        return _locked(target, action)
    except Exception:
        logger.exception("audio claim failed")
        return {"granted": False, "reason": "claim_error"}


def release(owner: str, generation: str, *, path: Optional[Path] = None) -> None:
    target = path or bus_path()

    def action() -> None:
        current = _read(target)
        if current.get("owner") == owner and current.get("generation") == generation:
            target.write_text("{}", encoding="utf-8")

    try:
        _locked(target, action)
    except Exception:
        logger.exception("audio release failed")


def still_owner(owner: str, generation: str, *, path: Optional[Path] = None) -> bool:
    current = _read(path or bus_path())
    return _live(current, time.time()) and current.get("owner") == owner and current.get("generation") == generation


def claims_path() -> Path:
    return bus_path().with_name("playback_claims.json")


def reset_playback_claims(*, session_uid: Any = None, path: Optional[Path] = None) -> None:
    """Drop prior playback dedup state when a new race session starts."""
    target = path or claims_path()

    def action() -> None:
        data = _claims(target)
        data["events"] = {}
        data["logical"] = {}
        if session_uid is not None:
            data["session_uid"] = str(session_uid)
        target.write_text(json.dumps(data), encoding="utf-8")

    try:
        _locked(target, action)
    except Exception:
        logger.exception("playback claims reset failed")


def audit_path() -> Path:
    return bus_path().with_name("playback.jsonl")


def logical_key(message: dict[str, Any]) -> str:
    """Identity of one radio line. A second publication of the same line is the same call."""
    top = str(message.get("logical_key") or "").strip()
    if top:
        return top
    ctx = message.get("context") if isinstance(message.get("context"), dict) else {}
    per_turn = str(ctx.get("logical_key") or "").strip()
    if per_turn:
        return per_turn
    topic = str(ctx.get("topic") or message.get("intent") or "").strip()
    if topic == "RADIO_CHECK":
        from telemetry.engineer_v2.contract import make_radio_check_logical_key

        eid = str(message.get("event_id") or ctx.get("turn_id") or "").strip()
        if eid:
            return make_radio_check_logical_key(eid)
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


def _claim_age(current: dict[str, Any], now: float) -> float:
    try:
        return now - float(current.get("at") or now)
    except (TypeError, ValueError):
        return 0.0


def _claim_never_started(current: dict[str, Any]) -> bool:
    return not (
        current.get("speak_served")
        or current.get("render_served")
        or current.get("playback_touched")
    )


def _maybe_expire_stuck_claim(
    events: dict[str, Any],
    ident: str,
    current: dict[str, Any],
    now: float,
) -> dict[str, Any]:
    state = str(current.get("state") or "")
    if state != "claimed" or not current.get("dynamic_tts") or not _claim_never_started(current):
        return current
    if _claim_age(current, now) <= CLAIM_STUCK_EXPIRE_S:
        return current
    expired = dict(current)
    expired["state"] = "expired"
    expired["expired_at"] = now
    events[ident] = expired
    log_delivery("failed", ident, reason="claim_expired", owner=current.get("owner"))
    return expired


def _grant_response(ident: str, row: dict[str, Any], *, idempotent: bool = False) -> dict[str, Any]:
    return {
        "granted": True,
        "event_id": ident,
        "state": row.get("state"),
        "claim_token": row.get("claim_token"),
        "grant_epoch": row.get("grant_epoch") or 1,
        "owner": row.get("owner"),
        "idempotent": idempotent,
    }


def claim_event(
    event_id: str,
    logical: str,
    owner: str,
    *,
    producer: str = "",
    renderer: str = "",
    repeat: bool = False,
    dynamic_tts: bool = False,
    path: Optional[Path] = None,
) -> dict[str, Any]:
    """One active grant per event. Same-owner reclaim is idempotent; stuck claims expire for system rescue."""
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
            current = _maybe_expire_stuck_claim(events, ident, current, now)
            state = str(current.get("state") or "")
            if (
                owner == current.get("owner")
                and state in {"claimed", "playing"}
                and not (current.get("speak_served") or current.get("render_served"))
            ):
                return _grant_response(ident, current, idempotent=True)
            if state == "expired":
                data["events"] = events
                target.write_text(json.dumps(data), encoding="utf-8")
                if is_system_event_owner(owner) and not current.get("system_rescued"):
                    claim_token = uuid.uuid4().hex
                    rescued = {
                        "logical": logical,
                        "owner": owner,
                        "state": "claimed",
                        "at": now,
                        "producer": producer or owner,
                        "renderer": renderer,
                        "claim_token": claim_token,
                        "grant_epoch": 1,
                        "system_rescued": True,
                        "rescued_from": current.get("owner"),
                        "dynamic_tts": bool(current.get("dynamic_tts")),
                    }
                    events[ident] = rescued
                    data["events"] = events
                    target.write_text(json.dumps(data), encoding="utf-8")
                    log_delivery("started", ident, owner=owner, producer=producer, renderer=renderer)
                    return _grant_response(ident, rescued)
                log_delivery("duplicate", ident, reason="duplicate_event", prior_state=state, owner=current.get("owner"))
                return {
                    "granted": False,
                    "reason": "duplicate_event",
                    "state": state,
                    "owner": current.get("owner"),
                }
            if _replay_blocked(current, now):
                if (
                    owner == current.get("owner")
                    and state in {"claimed", "playing"}
                    and not (current.get("speak_served") or current.get("render_served"))
                ):
                    return _grant_response(ident, current, idempotent=True)
                log_delivery(
                    "duplicate",
                    ident,
                    reason="duplicate_event",
                    prior_state=current.get("state"),
                    owner=current.get("owner"),
                )
                return {
                    "granted": False,
                    "reason": "duplicate_event",
                    "state": current.get("state"),
                    "owner": current.get("owner"),
                }
        from telemetry.engineer_v2.contract import is_driver_turn_logical, is_radio_check_logical

        skip_logical = not logical or is_driver_turn_logical(logical) or is_radio_check_logical(logical)
        other = None if skip_logical else logicals.get(logical)
        if other and other != ident and not repeat:
            previous = events.get(other) if isinstance(events.get(other), dict) else {}
            if _replay_blocked(previous, now):
                log_delivery("duplicate", ident, reason="duplicate_logical", other_event_id=other, prior_state=previous.get("state"))
                return {"granted": False, "reason": "duplicate_logical", "event_id": other, "state": previous.get("state")}
        claim_token = uuid.uuid4().hex
        events[ident] = {
            "logical": logical,
            "owner": owner,
            "state": "claimed",
            "at": now,
            "producer": producer,
            "renderer": renderer,
            "claim_token": claim_token,
            "grant_epoch": 1,
            "dynamic_tts": bool(dynamic_tts),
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
        log_delivery("started", ident, owner=owner, producer=producer, renderer=renderer)
        return _grant_response(ident, events[ident])

    try:
        return _locked(target, action)
    except Exception:
        logger.exception("audio event claim failed")
        log_delivery("failed", ident, reason="claim_error")
        return {"granted": False, "reason": "claim_error"}


def _replay_blocked(current: dict[str, Any], now: float) -> bool:
    """True when this id was already delivered or is still in progress.

    ``played`` never plays again. ``failed`` and a stale ``claimed`` can be
    retried so one audio error does not drop the line. A stuck ``playing``
    older than the hold window is treated as a dead player and can be retried.
    Once speak or render was served for this grant, it is never re-granted.
    """
    if current.get("speak_served") or current.get("render_served"):
        return True
    state = str(current.get("state") or "")
    try:
        age = now - float(current.get("at") or now)
    except (TypeError, ValueError):
        age = 0.0
    if state in {"played", "expired"}:
        if state == "played" and age > 5.0:
            return False
        return True
    if state == "playing":
        return age <= MAX_HOLD_S
    if state == "interrupted":
        return True
    if state == "claimed":
        if not current.get("dynamic_tts"):
            return True
        return age <= 30
    return False


def event_claim_block_reason(
    event_id: str,
    owner: str,
    *,
    claim_token: str = "",
    path: Optional[Path] = None,
) -> Optional[str]:
    """Return a refusal reason when this owner may not play or report playback."""
    target = path or claims_path()
    ident = str(event_id or "").strip()
    data = _claims(target)
    events = data["events"]
    current = events.get(ident) if ident else None
    if not isinstance(current, dict):
        return "no_claim"
    now = time.time()
    before = str(current.get("state") or "")
    current = _maybe_expire_stuck_claim(events, ident, current, now)
    state = str(current.get("state") or "")
    if state == "expired" and before != "expired":
        data["events"] = events
        try:
            target.write_text(json.dumps(data), encoding="utf-8")
        except Exception:
            logger.exception("expired claim was not persisted")
    if state == "expired":
        return "expired"
    if state == "played":
        return "played"
    if current.get("speak_served") or current.get("render_served"):
        return "served"
    if current.get("owner") != owner:
        return "not_owner"
    if not event_claim_owned(event_id, owner, claim_token=claim_token, path=path):
        if claim_token:
            return "wrong_token"
        return "not_owner"
    return None


def note_event_render_authorized(
    event_id: str,
    owner: str,
    *,
    claim_token: str = "",
    path: Optional[Path] = None,
) -> None:
    """Mark that /api/radio/render was allowed for this grant."""

    def action() -> None:
        data = _claims(path or claims_path())
        current = data["events"].get(str(event_id or "").strip())
        if not isinstance(current, dict):
            return
        if current.get("owner") != owner:
            return
        stored = str(current.get("claim_token") or "")
        if stored and claim_token and stored != claim_token:
            return
        current["render_served"] = True
        (path or claims_path()).write_text(json.dumps(data), encoding="utf-8")

    try:
        _locked(path or claims_path(), action)
    except Exception:
        logger.exception("render_served flag was not written")


def note_event_speak_authorized(
    event_id: str,
    owner: str,
    *,
    claim_token: str = "",
    path: Optional[Path] = None,
) -> None:
    """Mark that /api/radio/speak was allowed for this grant (blocks stale reclaim)."""

    def action() -> None:
        data = _claims(path or claims_path())
        current = data["events"].get(str(event_id or "").strip())
        if not isinstance(current, dict):
            return
        if current.get("owner") != owner:
            return
        stored = str(current.get("claim_token") or "")
        if stored and claim_token and stored != claim_token:
            return
        current["speak_served"] = True
        (path or claims_path()).write_text(json.dumps(data), encoding="utf-8")

    try:
        _locked(path or claims_path(), action)
    except Exception:
        logger.exception("speak_served flag was not written")


def event_claim_owned(
    event_id: str,
    owner: str,
    *,
    claim_token: str = "",
    path: Optional[Path] = None,
) -> bool:
    """True when this owner still holds the active grant (not superseded)."""
    target = path or claims_path()
    ident = str(event_id or "").strip()
    if not ident or not owner:
        return False
    data = _claims(target)
    current = data["events"].get(ident)
    if not isinstance(current, dict):
        return False
    if str(current.get("state") or "") in {"played", "expired"}:
        return False
    if current.get("owner") != owner:
        return False
    token = str(current.get("claim_token") or "")
    if token and claim_token and token != claim_token:
        return False
    return str(current.get("state") or "") in {"claimed", "playing"}


def finish_event(
    event_id: str,
    state: str,
    *,
    owner: str = "",
    renderer: str = "",
    claim_token: str = "",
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
            return {"ok": False, "reason": "no_claim"}
        reporter = str(owner or "").strip()
        if not reporter:
            return {"ok": False, "reason": "owner_required"}
        if current.get("owner") != reporter:
            return {"ok": False, "reason": "different_owner"}
        if str(current.get("state") or "") == "expired":
            return {"ok": False, "reason": "expired"}
        stored = str(current.get("claim_token") or "")
        if stored and claim_token and stored != claim_token:
            return {"ok": False, "reason": "wrong_token"}
        current["state"] = state
        if state in {"playing", "played"}:
            current["playback_touched"] = True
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
        mapped = {"played": "completed", "failed": "failed", "playing": "started"}.get(state)
        if mapped and mapped != "started":
            # "started" is already written by claim_event. Playing is the
            # browser's progress report and is kept on the claim row.
            log_delivery(mapped, ident, owner=str(current.get("owner") or owner), renderer=renderer or str(current.get("renderer") or ""))
        elif state == "playing":
            log_delivery("started", ident, owner=str(current.get("owner") or owner), renderer=renderer or str(current.get("renderer") or ""))
        return {"ok": True, "state": state}

    try:
        return _locked(target, action)
    except Exception:
        logger.exception("audio event finish failed")
        return {"ok": False, "reason": "finish_error"}


def snapshot(*, path: Optional[Path] = None) -> dict[str, Any]:
    current = _read(path or bus_path())
    if not _live(current, time.time()):
        return {"owner": None, "priority": None, "generation": None}
    return {"owner": current.get("owner"), "priority": current.get("priority"), "generation": current.get("generation")}
