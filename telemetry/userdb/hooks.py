from __future__ import annotations

import logging
from typing import Any, Optional

from telemetry.session_lifecycle import ENDED, INTERRUPTED, LIVE_CONFIRMED, get_lifecycle

logger = logging.getLogger("telemetry.userdb.hooks")

_RECORDER: Any = None


def register_recorder(recorder: Any) -> None:
    global _RECORDER
    _RECORDER = recorder


def get_recorder() -> Any:
    return _RECORDER


def on_live_message_published(entry: dict[str, Any], *, session_uid: Any, strategy: bool = False) -> None:
    rec = _RECORDER
    if rec is None:
        return
    try:
        if strategy:
            rec.offer_strategy(entry, session_uid=session_uid)
        else:
            rec.offer_radio(entry, session_uid=session_uid)
    except Exception:
        logger.exception("userdb radio hook failed")


def lifecycle_observer(event: str, payload: dict[str, Any]) -> None:
    rec = _RECORDER
    if rec is None:
        return
    rec._on_lifecycle_event(event, payload)


def _player_car_idx(player_car_index: Any) -> int:
    try:
        return int(player_car_index)
    except (TypeError, ValueError):
        return 0


def notify_prior_session_interrupted(session_uid: Any, *, reason: str) -> None:
    uid = str(session_uid or "")
    if not uid:
        return
    lifecycle_observer("session_interrupted", {"session_uid": uid, "reason": reason})


def notify_session_confirmed(
    result: dict[str, Any],
    *,
    session_uid: Any,
    track_id: Any,
    session_type: Any,
    player_car_index: Any = None,
    total_laps: Any = None,
) -> None:
    if result.get("ignored"):
        return
    lifecycle = get_lifecycle().view()
    if lifecycle.get("phase") != LIVE_CONFIRMED:
        return
    live = lifecycle.get("live") or {}
    idx = player_car_index if player_car_index is not None else live.get("player_car_index")
    try:
        race_laps = int(total_laps) if total_laps is not None else None
    except (TypeError, ValueError):
        race_laps = None
    payload = {
        "session_uid": str(session_uid),
        "track_id": track_id if track_id is not None else live.get("track_id"),
        "track_name": live.get("track_name"),
        "session_type": session_type if session_type is not None else live.get("session_type"),
        "player_car_idx": _player_car_idx(idx),
        "total_laps": race_laps,
        "lifecycle_result": result,
    }
    lifecycle_observer("session_confirmed", payload)


def notify_session_ended(session_uid: Any, *, reason: str) -> None:
    lifecycle_observer(
        "session_ended",
        {"session_uid": str(session_uid) if session_uid is not None else "", "reason": reason},
    )


def notify_session_interrupted(*, reason: str) -> None:
    live = get_lifecycle().view().get("live") or {}
    lifecycle_observer(
        "session_interrupted",
        {"live_session_uid": live.get("session_uid"), "reason": reason},
    )


def notify_phase_interrupted() -> None:
    if get_lifecycle().view().get("phase") == INTERRUPTED:
        notify_session_interrupted(reason="interrupted")


def notify_phase_ended() -> None:
    if get_lifecycle().view().get("phase") == ENDED:
        live = get_lifecycle().view().get("live") or {}
        notify_session_ended(live.get("session_uid"), reason="ended")