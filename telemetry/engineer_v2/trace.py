"""Append-only trace log for orchestrator and proactive radio (P6).

Each line is one JSON object validated against ``trace_schema.json`` (§4.1).
Nothing here calls OpenAI, writes Phase 5 ``action``, or opens the database.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from telemetry.lap_builder import find_backend_dir

_KINDS = frozenset({"driver_turn", "proactive_p6"})
_GUARD_PHASE5 = frozenset({"allowed", "held", "rejected"})
_GUARD_QUOTE = frozenset({"allowed", "stripped", "n/a"})
_GUARD_GROUNDING = frozenset({"passed", "rejected", "n/a"})
_LLM_ROLES = frozenset({"prefetch", "speak", "proactive_phrase", "regen"})
_CANDIDATE_DISP = frozenset({"kept", "dropped", "shadow"})
_SECRET_KEYS = frozenset(
    {
        "api_key",
        "authorization",
        "openai_api_key",
        "open_ai_api_key",
        "xi_api_key",
        "key",
    }
)
_SECRET_TOKEN_NAMES = frozenset({"auth_token", "access_token"})
_SK_TOKEN = re.compile(r"sk-[A-Za-z0-9_-]+")
_REDACTED = "[REDACTED]"
_ENV_SECRET_NAMES = ("OPENAI_API_KEY", "OPEN_AI_API_KEY", "ELEVENLABS_API_KEY")

_SCHEMA: Optional[dict[str, Any]] = None


def trace_schema_path() -> Path:
    return Path(__file__).resolve().parent / "trace_schema.json"


def default_trace_path() -> Path:
    return find_backend_dir() / "logs" / "engineer_v2" / "trace.jsonl"


def load_trace_schema() -> dict[str, Any]:
    global _SCHEMA
    if _SCHEMA is not None:
        return _SCHEMA
    raw = json.loads(trace_schema_path().read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("trace schema must be an object")
    _SCHEMA = raw
    return _SCHEMA


def new_trace_id() -> str:
    return "tr_" + uuid.uuid4().hex[:24]


def _normalize_key_name(key: Any) -> str:
    return str(key).lower().replace("-", "_")


def _key_segments(norm: str) -> tuple[str, ...]:
    return tuple(part for part in norm.split("_") if part)


def _is_secret_key(key: Any) -> bool:
    """Drop credential field names without stripping benign *token* count fields."""
    norm = _normalize_key_name(key)
    if norm in _SECRET_KEYS:
        return True
    segs = _key_segments(norm)
    if norm in _SECRET_TOKEN_NAMES:
        return True
    if any(seg == "token" for seg in segs):
        return True
    if "api_key" in segs:
        return True
    for index, seg in enumerate(segs):
        if seg == "api" and index + 1 < len(segs) and segs[index + 1] == "key":
            return True
    if "secret" in segs:
        return True
    if "password" in segs:
        return True
    if "authorization" in segs:
        return True
    return False


def _env_secret_values() -> tuple[str, ...]:
    values: list[str] = []
    for name in _ENV_SECRET_NAMES:
        raw = os.environ.get(name) or ""
        trimmed = raw.strip()
        if trimmed:
            values.append(trimmed)
    return tuple(values)


def _redact_string(text: str) -> str:
    if _SK_TOKEN.search(text):
        text = _SK_TOKEN.sub(_REDACTED, text)
    for secret in _env_secret_values():
        if secret in text:
            text = text.replace(secret, _REDACTED)
    return text


def scrub_secrets(value: Any) -> Any:
    """Drop secret-like keys and redact secret-like strings before logging."""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if _is_secret_key(key):
                continue
            out[str(key)] = scrub_secrets(item)
        return out
    if isinstance(value, list):
        return [scrub_secrets(item) for item in value]
    if isinstance(value, str):
        return _redact_string(value)
    return value


def _require_keys(obj: Mapping[str, Any], keys: Sequence[str], prefix: str, errors: list[str]) -> None:
    for key in keys:
        if key not in obj:
            errors.append(f"{prefix} missing {key!r}")


def validate_trace_record(record: Mapping[str, Any]) -> list[str]:
    """Return validation errors. Empty list means the record matches §4.1.

    ``trace_schema.json`` lists top-level required fields only; nested shapes for
    ``telemetry_inputs``, ``tools_called``, ``guards``, and the rest are enforced here.
    """
    errors: list[str] = []
    if not isinstance(record, Mapping):
        return ["record must be a mapping"]
    schema = load_trace_schema()
    _require_keys(record, schema.get("required") or [], "trace", errors)

    kind = record.get("kind")
    if kind not in _KINDS:
        errors.append(f"kind must be one of {sorted(_KINDS)}")

    lap = record.get("lap")
    if lap is not None and not (isinstance(lap, int) and not isinstance(lap, bool)):
        errors.append("lap must be integer or null")

    session_uid = record.get("session_uid")
    if session_uid is not None and not isinstance(session_uid, str):
        errors.append("session_uid must be string or null")

    if not isinstance(record.get("trigger"), dict):
        errors.append("trigger must be an object")

    telemetry = record.get("telemetry_inputs")
    if not isinstance(telemetry, list):
        errors.append("telemetry_inputs must be an array")
    else:
        for index, row in enumerate(telemetry):
            if not isinstance(row, dict):
                errors.append(f"telemetry_inputs[{index}] must be an object")
                continue
            _require_keys(row, ("field", "value", "source", "fresh", "age_s"), f"telemetry_inputs[{index}]", errors)
            if not isinstance(row.get("field"), str):
                errors.append(f"telemetry_inputs[{index}].field must be string")
            if not isinstance(row.get("source"), str):
                errors.append(f"telemetry_inputs[{index}].source must be string")
            if not isinstance(row.get("fresh"), bool):
                errors.append(f"telemetry_inputs[{index}].fresh must be boolean")
            age = row.get("age_s")
            if age is not None and not isinstance(age, (int, float)):
                errors.append(f"telemetry_inputs[{index}].age_s must be number or null")

    tools = record.get("tools_called")
    if not isinstance(tools, list):
        errors.append("tools_called must be an array")
    else:
        for index, row in enumerate(tools):
            if not isinstance(row, dict):
                errors.append(f"tools_called[{index}] must be an object")
                continue
            _require_keys(
                row,
                ("name", "args", "latency_ms", "available", "basis", "result", "error"),
                f"tools_called[{index}]",
                errors,
            )
            if not isinstance(row.get("name"), str):
                errors.append(f"tools_called[{index}].name must be string")
            if not isinstance(row.get("args"), dict):
                errors.append(f"tools_called[{index}].args must be object")
            if not isinstance(row.get("latency_ms"), (int, float)):
                errors.append(f"tools_called[{index}].latency_ms must be number")
            if not isinstance(row.get("available"), bool):
                errors.append(f"tools_called[{index}].available must be boolean")
            if not isinstance(row.get("basis"), dict):
                errors.append(f"tools_called[{index}].basis must be object")
            if not isinstance(row.get("result"), dict):
                errors.append(f"tools_called[{index}].result must be object")
            err = row.get("error")
            if err is not None and not isinstance(err, str):
                errors.append(f"tools_called[{index}].error must be string or null")

    models = record.get("models_used")
    if not isinstance(models, list):
        errors.append("models_used must be an array")
    else:
        for index, row in enumerate(models):
            if not isinstance(row, dict):
                errors.append(f"models_used[{index}] must be an object")
                continue
            _require_keys(row, ("name", "version"), f"models_used[{index}]", errors)

    outcomes = record.get("predicted_outcomes")
    if not isinstance(outcomes, list):
        errors.append("predicted_outcomes must be an array")

    phase5 = record.get("phase5_action")
    if not isinstance(phase5, dict):
        errors.append("phase5_action must be an object")
    else:
        _require_keys(phase5, ("action", "decision_fresh"), "phase5_action", errors)
        if not isinstance(phase5.get("decision_fresh"), bool):
            errors.append("phase5_action.decision_fresh must be boolean")
        action = phase5.get("action")
        if action is not None and not isinstance(action, str):
            errors.append("phase5_action.action must be string or null")

    evidence = record.get("evidence")
    if not isinstance(evidence, list) or any(not isinstance(item, str) for item in evidence):
        errors.append("evidence must be an array of strings")

    if not isinstance(record.get("spoken_text"), str):
        errors.append("spoken_text must be string")

    guards = record.get("guards")
    if not isinstance(guards, dict):
        errors.append("guards must be an object")
    else:
        _require_keys(guards, ("phase5_text", "grounding", "reason"), "guards", errors)
        if guards.get("phase5_text") not in _GUARD_PHASE5:
            errors.append("guards.phase5_text invalid")
        quote = guards.get("phase5_quote")
        if quote is not None and quote not in _GUARD_QUOTE:
            errors.append("guards.phase5_quote invalid")
        if guards.get("grounding") not in _GUARD_GROUNDING:
            errors.append("guards.grounding invalid")

    llm_calls = record.get("llm_calls")
    if not isinstance(llm_calls, list):
        errors.append("llm_calls must be an array")
    else:
        for index, row in enumerate(llm_calls):
            if not isinstance(row, dict):
                errors.append(f"llm_calls[{index}] must be an object")
                continue
            _require_keys(row, ("model", "prompt_tokens", "completion_tokens", "est_cost_usd"), f"llm_calls[{index}]", errors)
            role = row.get("role")
            if role is not None and role not in _LLM_ROLES:
                errors.append(f"llm_calls[{index}].role invalid")
            lat = row.get("latency_ms")
            if lat is not None and not isinstance(lat, (int, float)):
                errors.append(f"llm_calls[{index}].latency_ms must be number or null")

    latencies = record.get("latencies")
    if not isinstance(latencies, dict):
        errors.append("latencies must be an object")
    else:
        _require_keys(latencies, ("stt_ms", "ack_ms", "tts_ms", "speech_end_to_audio_ms"), "latencies", errors)
        for key in ("stt_ms", "ack_ms", "tts_ms", "speech_end_to_audio_ms", "orchestration_ms"):
            if key not in latencies:
                continue
            val = latencies[key]
            if val is not None and not isinstance(val, (int, float)):
                errors.append(f"latencies.{key} must be number or null")

    candidates = record.get("candidates")
    if not isinstance(candidates, list):
        errors.append("candidates must be an array")
    else:
        for index, row in enumerate(candidates):
            if not isinstance(row, dict):
                errors.append(f"candidates[{index}] must be an object")
                continue
            _require_keys(row, ("detector_id", "evidence", "spoken_candidate", "disposition"), f"candidates[{index}]", errors)
            if not isinstance(row.get("evidence"), list):
                errors.append(f"candidates[{index}].evidence must be array")
            if row.get("disposition") not in _CANDIDATE_DISP:
                errors.append(f"candidates[{index}].disposition invalid")

    fallback = record.get("fallback_reason")
    if fallback is not None and not isinstance(fallback, str):
        errors.append("fallback_reason must be string or null")

    if not isinstance(record.get("trace_id"), str) or not record.get("trace_id"):
        errors.append("trace_id must be non-empty string")
    if not isinstance(record.get("timestamp_utc"), str) or not record.get("timestamp_utc"):
        errors.append("timestamp_utc must be non-empty string")

    return errors


def append_trace_record(record: Mapping[str, Any], *, path: Optional[Path] = None) -> Path:
    """Validate, scrub secrets, append one JSON line. Raises ValueError when invalid."""
    cleaned = scrub_secrets(dict(record))
    problems = validate_trace_record(cleaned)
    if problems:
        raise ValueError("; ".join(problems))
    target = path or default_trace_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(cleaned, ensure_ascii=True, separators=(",", ":")) + "\n"
    with target.open("a", encoding="utf-8") as handle:
        handle.write(line)
    return target


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


__all__ = [
    "append_trace_record",
    "default_trace_path",
    "load_trace_schema",
    "new_trace_id",
    "scrub_secrets",
    "trace_schema_path",
    "utc_now_iso",
    "validate_trace_record",
]