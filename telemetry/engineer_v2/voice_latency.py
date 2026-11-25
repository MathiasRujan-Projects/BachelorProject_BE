"""End-to-end driver-question latency rows for live sessions (Build 2+).

Each driver turn registered from ``/api/race-engineer/talk`` appends one JSON
line under ``logs/voice_talkback/voice_latency.jsonl`` when
``/api/radio/speak`` completes that turn's talkback ``event_id``. Other speak
calls (P6 proactive, intro, etc.) do not register and are not logged here.

``speech_end_ms`` is stamped when push-to-talk ``record_until`` returns (before
STT on the API path, or client ``speech_end_unix_ms`` when supplied). The e2e
window ends when the full answer WAV is buffered at ``/api/radio/speak``.
``orchestration_ms`` is the tool-orchestrator wall clock through compose,
grounding, and fallback utterance selection (see ``run_tool_turn``).
Stage splits: STT, orchestration, TTS (``talk_wall_ms`` only when the client sends it on ``/talk``).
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
_PLAYBACK_STARTED_MS: dict[str, float] = {}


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


def note_playback_start(event_id: str, *, at_ms: Optional[float] = None) -> None:
    """Browser claimed the event — treat as playback-start time for latency rows."""
    ident = str(event_id or "").strip()
    if not ident:
        return
    with _LOCK:
        _PLAYBACK_STARTED_MS[ident] = float(at_ms if at_ms is not None else _now_ms())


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
        return None
    audio_ready_ms = _now_ms()
    speech_end = float(pending.get("speech_end_ms") or audio_ready_ms)
    with _LOCK:
        playback_start_ms = _PLAYBACK_STARTED_MS.pop(ident, None)
    e2e_ms = round(audio_ready_ms - speech_end, 2)
    playback_start_latency = (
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
            "speech_end_to_audio_ms": playback_start_latency if playback_start_latency is not None else e2e_ms,
            "speech_end_to_audio_ready_ms": e2e_ms,
        },
        "stages_ms": {
            "stt_final": stt_val,
            "intent_route": orch_val,
            "tools": pending.get("tool_exec_ms"),
            "llm": pending.get("llm_total_ms"),
            "tts_first_byte": pending.get("tts_first_byte_ms"),
            "playback_start": playback_start_latency if playback_start_latency is not None else e2e_ms,
            "audio_ready": e2e_ms,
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
    "note_playback_start",
    "pending_count",
    "register_driver_turn",
]