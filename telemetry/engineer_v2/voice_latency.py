"""End-to-end driver-question latency rows for live sessions (Build 2+).

Each completed talkback turn appends one JSON line under
``logs/voice_talkback/voice_latency.jsonl``. ``speech_end_to_audio_ms`` is
measured from PTT release or transcript-final (client) / talk request start
(API) through ``/api/radio/speak`` returning answer audio (browser playback
start proxy). Stage splits: STT, orchestration (LLM + tools), TTS.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Mapping, Optional

from telemetry.lap_builder import find_backend_dir

_LOCK = threading.Lock()
_PENDING: dict[str, dict[str, Any]] = {}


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
    }
    with _LOCK:
        _PENDING[ident] = row


def complete_driver_turn(
    event_id: str,
    *,
    tts_ms: Optional[float] = None,
    path: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    ident = str(event_id or "").strip()
    if not ident:
        return None
    with _LOCK:
        pending = _PENDING.pop(ident, None)
    if pending is None:
        pending = {"event_id": ident, "speech_end_ms": _now_ms()}
    audio_ready_ms = _now_ms()
    speech_end = float(pending.get("speech_end_ms") or audio_ready_ms)
    e2e_ms = round(audio_ready_ms - speech_end, 2)
    stt = pending.get("stt_ms")
    orchestration = pending.get("orchestration_ms")
    row: dict[str, Any] = {
        "event_id": ident,
        "trace_id": pending.get("trace_id"),
        "source": pending.get("source") or "voice",
        "question": pending.get("question") or "",
        "latencies_ms": {
            "stt_ms": round(float(stt), 2) if isinstance(stt, (int, float)) else None,
            "orchestration_ms": round(float(orchestration), 2) if isinstance(orchestration, (int, float)) else None,
            "tool_exec_ms": pending.get("tool_exec_ms"),
            "llm_total_ms": pending.get("llm_total_ms"),
            "talk_wall_ms": pending.get("talk_wall_ms"),
            "tts_ms": round(float(tts_ms), 2) if isinstance(tts_ms, (int, float)) else None,
            "speech_end_to_audio_ms": e2e_ms,
        },
        "completed_at_ms": round(audio_ready_ms, 2),
    }
    target = path or default_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=True) + "\n"
        with _LOCK:
            with target.open("a", encoding="utf-8") as handle:
                handle.write(line)
    except OSError:
        return row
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


__all__ = [
    "complete_driver_turn",
    "default_path",
    "extract_client_timing",
    "pending_count",
    "register_driver_turn",
]