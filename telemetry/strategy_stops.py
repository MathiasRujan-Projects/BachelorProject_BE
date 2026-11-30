"""Helpers for upcoming pit stops relative to the live lap."""
from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence


def live_lap_from(mapping: Optional[Mapping[str, Any]], *, default: int = 0) -> int:
    if not isinstance(mapping, Mapping):
        return default
    for key in ("live_lap", "lap"):
        raw = mapping.get(key)
        if raw is not None:
            try:
                return int(raw)
            except (TypeError, ValueError):
                continue
    return default


def upcoming_stops(stops: Any, live_lap: int, *, include_current: bool = False) -> list[dict[str, Any]]:
    """Stops at or after ``live_lap`` (default excludes a stop on the current lap)."""
    if not isinstance(stops, list):
        return []
    threshold = int(live_lap)
    kept: list[dict[str, Any]] = []
    for row in stops:
        if not isinstance(row, dict):
            continue
        try:
            lap = int(row["lap"])
        except (KeyError, TypeError, ValueError):
            continue
        if lap < threshold and not (include_current and lap == threshold):
            continue
        kept.append(dict(row))
    return kept


def filter_strategy_stops(strategy: Optional[Mapping[str, Any]], live_lap: int) -> dict[str, Any]:
    """Return a shallow copy of strategy with ``stops`` limited to upcoming stops."""
    if not isinstance(strategy, Mapping):
        return {}
    out = dict(strategy)
    raw = strategy.get("stops")
    out["stops"] = upcoming_stops(raw, live_lap)
    out["stops_remaining"] = len(out["stops"])
    return out


__all__ = ["filter_strategy_stops", "live_lap_from", "upcoming_stops"]