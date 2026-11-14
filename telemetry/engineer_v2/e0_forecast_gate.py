"""Validate and interpret ``reports/phase5_forecast_vs_persistence.json`` (E0)."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from telemetry.strategy_model import MODEL_VERSION

E0_SCHEMA = "phase5_forecast_vs_persistence_v1"
_ALIAS_KEYS = frozenset({"forecast_beats_persistence", "beats_persistence"})


def e0_mae_margin() -> float:
    raw = os.environ.get("F1_E0_MAE_MARGIN", "0.05").strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 0.05


def e0_clock_skew_minutes() -> int:
    raw = os.environ.get("F1_E0_CLOCK_SKEW_MINUTES", "10").strip()
    try:
        return max(0, int(float(raw)))
    except ValueError:
        return 10


def e0_artifact_max_age_days() -> int:
    raw = os.environ.get("F1_E0_ARTIFACT_MAX_AGE_DAYS", "365").strip()
    try:
        return max(1, int(float(raw)))
    except ValueError:
        return 365


def _parse_utc(value: str) -> Optional[datetime]:
    try:
        text = value.strip().replace("Z", "+00:00")
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def validate_e0_artifact(data: Any, *, now: Optional[datetime] = None) -> tuple[bool, Optional[str]]:
    """Return (ok, reason). ``ok`` means ``beats_persistence`` may be trusted."""
    if not isinstance(data, dict):
        return False, "not_object"
    if data.get("schema") != E0_SCHEMA:
        return False, "schema_mismatch"
    beats = data.get("beats_persistence")
    if beats is not False and beats is not True:
        return False, "beats_not_strict_bool"
    for alias in _ALIAS_KEYS:
        if alias not in data:
            continue
        other = data[alias]
        if other is not False and other is not True:
            return False, "alias_not_strict_bool"
        if other is not beats:
            return False, "alias_conflict"
    generated = data.get("generated_at_utc")
    if not isinstance(generated, str):
        return False, "generated_at_missing"
    stamp = _parse_utc(generated)
    if stamp is None:
        return False, "generated_at_invalid"
    now = now or datetime.now(timezone.utc)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    age_seconds = (now - stamp).total_seconds()
    if age_seconds < -e0_clock_skew_minutes() * 60:
        return False, "generated_at_future"
    age_days = age_seconds / 86400.0
    if age_days > e0_artifact_max_age_days():
        return False, "artifact_stale"
    model_ver = data.get("phase5_model_version")
    if not isinstance(model_ver, str) or not model_ver:
        return False, "model_version_missing"
    if model_ver != MODEL_VERSION:
        return False, "model_version_mismatch"
    data_ver = data.get("data_version")
    expected_data = data.get("expected_data_version")
    if expected_data is not None and data_ver != expected_data:
        return False, "data_version_mismatch"
    return True, None


def e0_gate_passed(data: dict[str, Any]) -> bool:
    ok, _reason = validate_e0_artifact(data)
    return ok and data.get("beats_persistence") is True


def load_e0_artifact_dict(path: Path) -> Optional[dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


__all__ = [
    "E0_SCHEMA",
    "e0_artifact_max_age_days",
    "e0_clock_skew_minutes",
    "e0_gate_passed",
    "e0_mae_margin",
    "load_e0_artifact_dict",
    "validate_e0_artifact",
]