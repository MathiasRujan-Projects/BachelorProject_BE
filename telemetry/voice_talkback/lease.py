"""Shared playback lease between the browser radio and talkback.

The render endpoint writes how long the WAV it just returned should occupy
the speakers. Talkback waits, up to a bound, before a non-critical reply.
"""
from __future__ import annotations

import json
import time
from typing import Any, Optional

from telemetry.lap_builder import find_backend_dir


def lease_path():
    return find_backend_dir() / "logs" / "voice_talkback" / "playback_lease.json"


def note_playback(wav: bytes, plan: Any = None) -> None:
    if not wav:
        return
    from telemetry.voice_talkback.arbiter import CRITICAL, URGENT, _wav_seconds

    blob = json.dumps(plan or [])
    priority = CRITICAL if "PIT_002" in blob else URGENT
    payload = {
        "until": time.time() + _wav_seconds(wav),
        "priority": priority,
        "seconds": round(_wav_seconds(wav), 3),
    }
    path = lease_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def active_lease() -> Optional[dict[str, Any]]:
    try:
        data = json.loads(lease_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if time.time() >= float(data.get("until") or 0):
        return None
    return data


def wait_for_speakers(max_wait: float = 12.0) -> str:
    """Block the caller, not the telemetry process, until the lease expires."""
    deadline = time.monotonic() + max(0.0, max_wait)
    while True:
        lease = active_lease()
        if lease is None:
            return "clear"
        if time.monotonic() >= deadline:
            return "held"
        time.sleep(0.05)
