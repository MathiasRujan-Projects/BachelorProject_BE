"""Latest race brief for radio questions. Written every lap, including quiet ones."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from telemetry.lap_builder import find_backend_dir
from telemetry.radio_importance import (
    gap_closed_ms,
    observed_driver_controls,
    push_gap_sample,
    score_importance,
    speak_allowed,
)

NOTE_LIMIT = 8


def brief_path() -> Path:
    return find_backend_dir() / "models" / "phase4" / "race_brief.json"


def empty_brief() -> dict[str, Any]:
    return {
        "updated_utc": None,
        "session_uid": None,
        "vehicle_idx": None,
        "lap": None,
        "live_lap": None,
        "action": None,
        "decision_reason": None,
        "confidence": None,
        "importance": 0,
        "radio_code": "quiet",
        "radio_line": "",
        "speak": False,
        "reasons": [],
        "pace": {},
        "tyres": {},
        "fuel": {},
        "gaps": {},
        "repairs": [],
        "driver_controls": observed_driver_controls(None),
        "predictions": {},
        "strategy": {},
        "forecast": {},
        "gap_history": [],
        "driver_notes": [],
        "last_spoken": None,
    }


def read_brief(path: Optional[Path] = None) -> dict[str, Any]:
    target = path or brief_path()
    base = empty_brief()
    if not target.exists():
        return base
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return base
    if not isinstance(data, dict):
        return base
    base.update(data)
    if not isinstance(base.get("driver_notes"), list):
        base["driver_notes"] = []
    if not isinstance(base.get("gap_history"), list):
        base["gap_history"] = []
    return base


def write_brief(payload: dict[str, Any], path: Optional[Path] = None) -> Path:
    target = path or brief_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=True), encoding="utf-8")
    tmp.replace(target)
    return target


def clear_brief(path: Optional[Path] = None) -> Path:
    return write_brief(empty_brief(), path)


def rewind_brief(lap: int, path: Optional[Path] = None) -> dict[str, Any]:
    """After a flashback to the lap after ``lap``: forget every later lap, keep the driver's notes."""
    brief = read_brief(path)
    history = [h for h in brief["gap_history"] if isinstance(h, dict) and int(h.get("lap", 0)) <= lap]
    spoken = brief.get("last_spoken")
    if isinstance(spoken, dict) and int(spoken.get("lap") or 0) > lap:
        spoken = None
    if brief.get("lap") is not None and int(brief["lap"]) > lap:
        kept = {k: brief.get(k) for k in ("session_uid", "vehicle_idx", "driver_notes", "driver_controls")}
        brief = {**empty_brief(), **kept}
    brief["gap_history"] = history
    brief["last_spoken"] = spoken
    brief["updated_utc"] = _now()
    write_brief(brief, path)
    return brief


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def append_note(text: str, path: Optional[Path] = None) -> dict[str, Any]:
    clean = " ".join(str(text or "").split())
    if not clean:
        raise ValueError("text required")
    brief = read_brief(path)
    notes = [n for n in (brief.get("driver_notes") or []) if isinstance(n, dict)]
    notes.append({"utc": _now(), "text": clean[:500]})
    brief["driver_notes"] = notes[-NOTE_LIMIT:]
    brief["updated_utc"] = _now()
    write_brief(brief, path)
    return brief


def plan_radio(
    previous: dict[str, Any],
    *,
    lap: int,
    live_lap: int,
    session_uid: Any = None,
    vehicle_idx: Any = None,
    action: Optional[str] = None,
    decision_reason: Optional[str] = None,
    confidence: Optional[float] = None,
    delta_previous_ms: Optional[float] = None,
    pace_delta_ms: Optional[float] = None,
    wear_delta: Optional[float] = None,
    tyre_age: Optional[float] = None,
    gap_ahead_ms: Optional[float] = None,
    gap_behind_ms: Optional[float] = None,
    gap_leader_ms: Optional[float] = None,
    repair_reasons: Optional[list[str]] = None,
    driver_controls: Optional[dict[str, Any]] = None,
    pace: Optional[dict[str, Any]] = None,
    tyres: Optional[dict[str, Any]] = None,
    fuel: Optional[dict[str, Any]] = None,
    predictions: Optional[dict[str, Any]] = None,
    strategy: Optional[dict[str, Any]] = None,
    forecast: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Merge this lap into a brief. Does not write the file."""
    history = push_gap_sample(
        previous.get("gap_history") or [],
        lap,
        gap_ahead_ms,
        gap_behind_ms,
    )
    importance = score_importance(
        action=action,
        delta_previous_ms=delta_previous_ms,
        pace_delta_ms=pace_delta_ms,
        wear_delta=wear_delta,
        tyre_age=tyre_age,
        gap_ahead_ms=gap_ahead_ms,
        gap_ahead_closed_ms=gap_closed_ms(history, "ahead_ms"),
        gap_behind_ms=gap_behind_ms,
        gap_behind_gained_ms=gap_closed_ms(history, "behind_ms"),
        repair_reasons=repair_reasons or [],
    )
    speak = speak_allowed(importance, previous.get("last_spoken") if isinstance(previous.get("last_spoken"), dict) else None)
    last_spoken = previous.get("last_spoken")
    if speak:
        last_spoken = {"code": importance["code"], "score": importance["score"], "lap": int(lap)}
    notes = [n for n in (previous.get("driver_notes") or []) if isinstance(n, dict)]
    controls = driver_controls if driver_controls is not None else previous.get("driver_controls")
    if not isinstance(controls, dict):
        controls = observed_driver_controls(None)
    return {
        "updated_utc": _now(),
        "session_uid": None if session_uid is None else str(session_uid),
        "vehicle_idx": vehicle_idx,
        "lap": int(lap),
        "live_lap": int(live_lap),
        "action": action,
        "decision_reason": decision_reason,
        "confidence": confidence,
        "importance": importance["score"],
        "radio_code": importance["code"],
        "radio_line": importance["line"],
        "speak": speak,
        "reasons": importance["reasons"],
        "pace": pace or {},
        "tyres": tyres or {},
        "fuel": fuel or {},
        "gaps": {
            "ahead_ms": gap_ahead_ms,
            "behind_ms": gap_behind_ms,
            "leader_ms": gap_leader_ms,
            "ahead_closed_ms": gap_closed_ms(history, "ahead_ms"),
            "behind_gained_ms": gap_closed_ms(history, "behind_ms"),
        },
        "repairs": list(repair_reasons or []),
        "driver_controls": controls,
        "predictions": predictions or {},
        "strategy": strategy or {},
        "forecast": forecast or {},
        "gap_history": history,
        "driver_notes": notes,
        "last_spoken": last_spoken,
    }


def commit_radio(brief: dict[str, Any], path: Optional[Path] = None) -> dict[str, Any]:
    write_brief(brief, path)
    return brief
