"""Deterministic derived race metrics for orchestrator grounding (Build 2.3)."""
from __future__ import annotations

import math
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.contract import RaceFacts


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _gap_s(facts: RaceFacts, side: str) -> Optional[float]:
    item = facts.gap_ahead_s if side == "ahead" else facts.gap_behind_s
    if item is None or not item.fresh:
        return None
    return _finite(item.value)


def _gap_trend_s(facts: RaceFacts, side: str) -> Optional[float]:
    item = facts.gap_ahead_trend_s if side == "ahead" else facts.gap_behind_trend_s
    if item is None or not item.fresh:
        return None
    return _finite(item.value)


def _laps_remaining(facts: RaceFacts) -> Optional[int]:
    total = facts.total_laps
    live = facts.live_lap
    if total is None or live is None or not total.fresh or not live.fresh:
        return None
    total_n = _finite(total.value)
    live_n = _finite(live.value)
    if total_n is None or live_n is None:
        return None
    remaining = int(round(total_n)) - int(round(live_n)) + 1
    return remaining if remaining >= 1 else None


def _stint_laps_remaining(facts: RaceFacts) -> Optional[float]:
    cliff = facts.fact("tyre_laps_to_cliff") if hasattr(facts, "fact") else None
    if cliff is None or not cliff.fresh:
        return None
    return _finite(cliff.value)


def compute_derived_metrics(
    facts: RaceFacts,
    *,
    operation: str,
    side: str = "ahead",
    gap_s: Optional[float] = None,
    gap_trend_per_lap_s: Optional[float] = None,
    pace_delta_ms: Optional[float] = None,
) -> dict[str, Any]:
    """Return a labelled dict for ``compute_derived_metrics`` tool results."""
    op = str(operation or "").strip().lower().replace("-", "_")
    out: dict[str, Any] = {
        "data_kind": "derived",
        "operation": op,
        "available": False,
    }
    if op == "gap_trend_per_lap":
        trend = gap_trend_per_lap_s if gap_trend_per_lap_s is not None else _gap_trend_s(facts, side)
        if trend is not None:
            out["available"] = True
            out["gap_trend_per_lap_s"] = round(trend, 3)
            out["side"] = side
        return out
    if op == "laps_to_catch":
        gap = gap_s if gap_s is not None else _gap_s(facts, side)
        trend = gap_trend_per_lap_s if gap_trend_per_lap_s is not None else _gap_trend_s(facts, side)
        if gap is not None and trend is not None and abs(trend) > 1e-6:
            laps = gap / abs(trend)
            out["available"] = True
            out["laps_to_close"] = round(laps, 2)
            out["gap_s"] = round(gap, 3)
            out["gap_trend_per_lap_s"] = round(trend, 3)
            out["side"] = side
        return out
    if op == "lap_time_delta":
        player = facts.player_last_lap_ms
        car = facts.car_ahead if side == "ahead" else facts.car_behind
        if player is None or car is None or car.last_lap_ms is None:
            return out
        if not player.fresh or not car.last_lap_ms.fresh:
            return out
        ours = _finite(player.value)
        theirs = _finite(car.last_lap_ms.value)
        if ours is None or theirs is None:
            return out
        delta_ms = int(round(theirs - ours))
        out["available"] = True
        out["delta_ms"] = delta_ms
        out["faster_car"] = "rival" if delta_ms < 0 else "player" if delta_ms > 0 else "matched"
        out["side"] = side
        return out
    if op == "pace_delta_ms" and pace_delta_ms is not None:
        out["available"] = True
        out["pace_delta_ms"] = int(round(pace_delta_ms))
        return out
    if op == "stint_laps_remaining":
        remaining = _stint_laps_remaining(facts)
        if remaining is not None:
            out["available"] = True
            out["stint_laps_remaining"] = round(remaining, 2)
        return out
    if op == "race_laps_remaining":
        rem = _laps_remaining(facts)
        if rem is not None:
            out["available"] = True
            out["race_laps_remaining"] = rem
        return out
    return out


def compute_from_args(facts: RaceFacts, args: Mapping[str, Any]) -> dict[str, Any]:
    side = str(args.get("side") or "ahead").strip().lower()
    if side not in ("ahead", "behind"):
        side = "ahead"
    return compute_derived_metrics(
        facts,
        operation=str(args.get("operation") or ""),
        side=side,
        gap_s=_finite(args.get("gap_s")),
        gap_trend_per_lap_s=_finite(args.get("gap_trend_per_lap_s")),
        pace_delta_ms=_finite(args.get("pace_delta_ms")),
    )


__all__ = ["compute_derived_metrics", "compute_from_args"]