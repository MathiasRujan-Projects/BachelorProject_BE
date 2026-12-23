"""End-to-end driver-question latency rows for live sessions (Build 2+).

Each driver turn registered from ``/api/race-engineer/talk`` appends one JSON
line under ``logs/voice_talkback/voice_latency.jsonl`` when ``/api/radio/speak``
completes that turn's talkback ``event_id``. Other speak calls (P6 proactive,
intro, holding acks, etc.) do not register and are not logged here.

``speech_end_ms`` is stamped when push-to-talk ``record_until`` returns (before
STT on the API path, or client ``speech_end_unix_ms`` when supplied).

**Playback start** (``speech_end_to_audio_ms`` / ``stages_ms.playback_start``) is
the time the answer audio actually starts (browser ``/api/radio/playback`` with
``playing``, or WAV returned from speak when no earlier report arrived).
``speech_end_to_audio_ready_ms`` / ``stages_ms.audio_ready`` is when speak
finishes buffering the WAV.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.trace import scrub_secrets
from telemetry.lap_builder import find_backend_dir

_LOCK = threading.Lock()
_PENDING: dict[str, dict[str, Any]] = {}
# Rows already appended; playback_start may arrive after speak sealed the row.
_PATCHABLE: dict[str, dict[str, Any]] = {}


def default_path() -> Path:
    return find_backend_dir() / "logs" / "voice_talkback" / "voice_latency.jsonl"


def _now_ms() -> float:
    return time.time() * 1000.0


def register_driver_turn(
    event_id: str,
    *,
    trace_id: Optional[str] = None,
    question: str = "",
    speech_end_ms: Optional[float] = None,
    stt_ms: Optional[float] = None,
    orchestration_ms: Optional[float] = None,
    talk_wall_ms: Optional[float] = None,
    tool_exec_ms: Optional[float] = None,
    llm_total_ms: Optional[float] = None,
    source: str = "voice",
) -> None:
    ident = str(event_id or "").strip()
    if not ident:
        return
    row = {
        "event_id": ident,
        "trace_id": trace_id,
        "question": question,
        "speech_end_ms": speech_end_ms if speech_end_ms is not None else _now_ms(),
        "stt_ms": stt_ms,
        "orchestration_ms": orchestration_ms,
        "talk_wall_ms": talk_wall_ms,
        "tool_exec_ms": tool_exec_ms,
        "llm_total_ms": llm_total_ms,
        "source": source,
        "registered_at_ms": _now_ms(),
        "playback_start_ms": None,
    }
    with _LOCK:
        _PENDING[ident] = row


def note_playback_start(event_id: str, *, at_ms: Optional[float] = None, kind: str = "") -> bool:
    """Record when answer audio starts playing (talkback answer ``event_id`` only).

    Holding-ack claims are ignored so they do not steal the driver's latency row.
    """
    ident = str(event_id or "").strip()
    if not ident or str(kind or "").strip().lower() == "talkback_ack":
        return False
    stamp = float(at_ms if at_ms is not None else _now_ms())
    with _LOCK:
        pending = _PENDING.get(ident)
        if pending is not None:
            pending["playback_start_ms"] = stamp
            return True
        patchable = _PATCHABLE.get(ident)
        if patchable is None:
            return False
        speech_end = float(patchable.get("speech_end_ms") or stamp)
        latency = round(stamp - speech_end, 2)
        path = patchable.get("path")
        row = patchable.get("row")
    if not isinstance(row, dict) or path is None:
        return False
    row = dict(row)
    row["latencies_ms"] = dict(row.get("latencies_ms") or {})
    row["stages_ms"] = dict(row.get("stages_ms") or {})
    row["latencies_ms"]["speech_end_to_audio_ms"] = latency
    row["stages_ms"]["playback_start"] = latency
    row["playback_start_recorded_at_ms"] = stamp
    _rewrite_row(path, ident, row)
    with _LOCK:
        _PATCHABLE.pop(ident, None)
    return True


def _rewrite_row(path: Path, event_id: str, row: dict[str, Any]) -> None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    except OSError:
        return
    out: list[str] = []
    replaced = False
    for line in lines:
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            out.append(line)
            continue
        if str(parsed.get("event_id") or "") == event_id:
            out.append(json.dumps(scrub_secrets(row), ensure_ascii=True))
            replaced = True
        else:
            out.append(line)
    if not replaced:
        out.append(json.dumps(scrub_secrets(row), ensure_ascii=True))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(out) + ("\n" if out else ""), encoding="utf-8")
    except OSError:
        pass


def complete_driver_turn(
    event_id: str,
    *,
    tts_ms: Optional[float] = None,
    path: Optional[Path] = None,
    playback_start_proxy: bool = True,
) -> Optional[dict[str, Any]]:
    ident = str(event_id or "").strip()
    if not ident:
        return None
    with _LOCK:
        pending = _PENDING.pop(ident, None)
    if pending is None:
        return None
    audio_ready_ms = _now_ms()
    raw_end = pending.get("speech_end_ms")
    speech_end = float(raw_end if raw_end is not None else audio_ready_ms)
    playback_start_ms = pending.get("playback_start_ms")
    if playback_start_ms is None and playback_start_proxy:
        playback_start_ms = audio_ready_ms
    e2e_ready_ms = round(audio_ready_ms - speech_end, 2)
    playback_latency = (
        round(float(playback_start_ms) - speech_end, 2)
        if playback_start_ms is not None
        else None
    )
    stt = pending.get("stt_ms")
    orchestration = pending.get("orchestration_ms")
    tts_val = round(float(tts_ms), 2) if isinstance(tts_ms, (int, float)) else None
    stt_val = round(float(stt), 2) if isinstance(stt, (int, float)) else None
    orch_val = round(float(orchestration), 2) if isinstance(orchestration, (int, float)) else None
    row: dict[str, Any] = {
        "event_id": ident,
        "trace_id": pending.get("trace_id"),
        "source": pending.get("source") or "voice",
        "question": pending.get("question") or "",
        "latencies_ms": {
            "stt_ms": stt_val,
            "orchestration_ms": orch_val,
            "tool_exec_ms": pending.get("tool_exec_ms"),
            "llm_total_ms": pending.get("llm_total_ms"),
            "talk_wall_ms": pending.get("talk_wall_ms"),
            "tts_ms": tts_val,
            "speech_end_to_audio_ms": playback_latency,
            "speech_end_to_audio_ready_ms": e2e_ready_ms,
        },
        "stages_ms": {
            "stt_final": stt_val,
            "intent_route": orch_val,
            "tools": pending.get("tool_exec_ms"),
            "llm": pending.get("llm_total_ms"),
            "tts_first_byte": pending.get("tts_first_byte_ms"),
            "playback_start": playback_latency,
            "audio_ready": e2e_ready_ms,
        },
        "completed_at_ms": round(audio_ready_ms, 2),
    }
    target = path or default_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(scrub_secrets(row), ensure_ascii=True) + "\n"
        with _LOCK:
            with target.open("a", encoding="utf-8") as handle:
                handle.write(line)
    except OSError:
        return row
    if pending.get("playback_start_ms") is None:
        with _LOCK:
            _PATCHABLE[ident] = {
                "speech_end_ms": speech_end,
                "path": target,
                "row": row,
            }
    return row


def pending_count() -> int:
    with _LOCK:
        return len(_PENDING)


def extract_client_timing(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        return {}
    block = payload.get("timing")
    if not isinstance(block, Mapping):
        return {}
    out: dict[str, Any] = {}
    for key in ("stt_ms", "speech_end_unix_ms", "talk_wall_ms"):
        val = block.get(key)
        if isinstance(val, (int, float)):
            out[key] = float(val)
    return out


def reset_latency_state_for_tests() -> None:
    with _LOCK:
        _PENDING.clear()
        _PATCHABLE.clear()


__all__ = [
    "complete_driver_turn",
    "default_path",
    "extract_client_timing",
    "note_playback_start",
    "pending_count",
    "register_driver_turn",
    "reset_latency_state_for_tests",
]