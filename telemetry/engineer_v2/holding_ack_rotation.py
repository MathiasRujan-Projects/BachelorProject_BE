"""Least-recently-used rotation for prerecorded holding-ack lines."""
from __future__ import annotations

import threading
from typing import Optional, Sequence

from telemetry.phase9_radio import BY_ID, HOLDING_ACK_IDS

_LOCK = threading.Lock()
_LAST_ID: Optional[str] = None
_USE_COUNT: dict[str, int] = {clip_id: 0 for clip_id in HOLDING_ACK_IDS}


def reset_holding_ack_rotation() -> None:
    """Test helper: clear rotation memory."""
    global _LAST_ID
    with _LOCK:
        _LAST_ID = None
        for clip_id in HOLDING_ACK_IDS:
            _USE_COUNT[clip_id] = 0


def pick_holding_ack_id(available: Sequence[str]) -> Optional[str]:
    """Pick the next ack clip id: no immediate repeat, prefer least-recently-used."""
    pool = [clip_id for clip_id in HOLDING_ACK_IDS if clip_id in available]
    if not pool:
        return None
    global _LAST_ID
    with _LOCK:
        if len(pool) == 1:
            choice = pool[0]
        else:
            non_repeat = [clip_id for clip_id in pool if clip_id != _LAST_ID]
            candidates = non_repeat or pool
            choice = min(candidates, key=lambda clip_id: (_USE_COUNT.get(clip_id, 0), clip_id))
        _LAST_ID = choice
        _USE_COUNT[choice] = _USE_COUNT.get(choice, 0) + 1
        return choice


def clip_payload(clip_id: str) -> Optional[dict]:
    row = BY_ID.get(clip_id)
    if not row:
        return None
    text = str(row.get("text") or "").strip()
    if not text:
        return None
    return {"id": clip_id, "text": text, "clips": [{"message": clip_id}]}


__all__ = ["clip_payload", "pick_holding_ack_id", "reset_holding_ack_rotation"]