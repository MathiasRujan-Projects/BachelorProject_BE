"""Detect pit exit from live race_state and read fitted compound from UDP car status."""
from __future__ import annotations

from typing import Any, Mapping, Optional

from telemetry.strategy_sim import DRY_CODES


def _int(v: Any) -> Optional[int]:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def player_vehicle_idx(telemetry: Mapping[str, Any]) -> Optional[int]:
    raw = telemetry.get("player_car_index")
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def player_race_state(telemetry: Mapping[str, Any]) -> dict[str, Any]:
    rs = telemetry.get("race_state")
    return rs if isinstance(rs, dict) else {}


def pit_exit_edge(
    *,
    prev_pit_status: Optional[int],
    prev_num_pit_stops: Optional[int],
    pit_status: int,
    num_pit_stops: int,
) -> bool:
    """True on the first poll where the car has left the pit lane."""
    if prev_pit_status in (1, 2) and pit_status == 0:
        return True
    if prev_num_pit_stops is not None and num_pit_stops > prev_num_pit_stops:
        return True
    return False


def compound_known_at_exit(code: Optional[int]) -> bool:
    if code is None:
        return False
    try:
        c = int(code)
    except (TypeError, ValueError):
        return False
    if c <= 0:
        return False
    return c in DRY_CODES or c in (7, 8, 22)


def player_compound_code(telemetry: Mapping[str, Any], *, vehicle_idx: Optional[int] = None) -> Optional[int]:
    """Fitted compound from the latest car status packet, not the lap table."""
    idx = vehicle_idx if vehicle_idx is not None else player_vehicle_idx(telemetry)
    tyre = telemetry.get("tyre_data")
    if isinstance(tyre, dict):
        actual = _int(tyre.get("tyre_compound_actual"))
        if compound_known_at_exit(actual):
            return actual
        visual = _int(tyre.get("tyre_compound_visual"))
        if compound_known_at_exit(visual):
            return visual
    if idx is None:
        return None
    for row in telemetry.get("cars_compounds") or []:
        if not isinstance(row, dict):
            continue
        if _int(row.get("index")) != idx:
            continue
        actual = _int(row.get("tyre_compound_actual"))
        if compound_known_at_exit(actual):
            return actual
        visual = _int(row.get("tyre_compound_visual"))
        if compound_known_at_exit(visual):
            return visual
    return None