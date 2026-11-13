"""Close-battle awareness and opening-lap feedback.

Gap commentary is useful while a car is closing from a distance. It is not
useful once the driver is already alongside that car. BOX, damage and
race-control calls are never dropped here.
"""
from __future__ import annotations

from typing import Any, Optional

ACTIVE_BATTLE_MS = 350.0
BEHIND_CODES = frozenset({"behind_close", "behind_gain", "defend"})
AHEAD_CODES = frozenset({"attack", "ahead_close"})
CRITICAL_CODES = frozenset({"box", "fuel_critical", "repair"})


def _code(value: Any) -> str:
    return str(value or "").split(":", 1)[0]


def obvious_battle(code: Any, gap_ahead_ms: Optional[float], gap_behind_ms: Optional[float]) -> bool:
    """True when the line would describe a fight the driver can already see."""
    name = _code(code)
    if name in BEHIND_CODES and gap_behind_ms is not None and 0 < float(gap_behind_ms) <= ACTIVE_BATTLE_MS:
        return True
    if name in AHEAD_CODES and gap_ahead_ms is not None and 0 < float(gap_ahead_ms) <= ACTIVE_BATTLE_MS:
        return True
    return False


def opening_lap_line(grid_position: Optional[int], position: Optional[int]) -> Optional[str]:
    """One calm line after lap 1. A single place is not treated as a story."""
    if grid_position is None or position is None:
        return None
    try:
        start = int(grid_position)
        now = int(position)
    except (TypeError, ValueError):
        return None
    if start < 1 or now < 1:
        return None
    gained = start - now
    if gained >= 2:
        places = "place" if gained == 1 else "places"
        return f"Great start. Up {gained} {places}."
    if gained <= -2:
        return "We lost places at the start. Long race ahead."
    return "Clean opening lap. Let's settle into the pace."


def _live_position(telemetry: Optional[dict[str, Any]]) -> Optional[int]:
    if not isinstance(telemetry, dict):
        return None
    race = telemetry.get("race_state") if isinstance(telemetry.get("race_state"), dict) else {}
    lap = telemetry.get("lap") if isinstance(telemetry.get("lap"), dict) else {}
    for raw in (race.get("position"), lap.get("car_position")):
        try:
            number = int(raw)
        except (TypeError, ValueError):
            continue
        if number > 0:
            return number
    return None


def _live_ahead_ms(telemetry: Optional[dict[str, Any]]) -> Optional[float]:
    if not isinstance(telemetry, dict):
        return None
    race = telemetry.get("race_state") if isinstance(telemetry.get("race_state"), dict) else {}
    try:
        value = float(race.get("delta_to_car_in_front"))
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return value


def revalidate(message: Optional[dict[str, Any]], telemetry: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Decide whether a queued line is still worth playing.

    A missing live sample does not invent a contradiction, so the line is kept.
    Critical calls are kept even when the sample disagrees.
    """
    if not isinstance(message, dict):
        return {"play": False, "reason": "missing_message"}
    context = message.get("context") if isinstance(message.get("context"), dict) else {}
    code = _code(context.get("radio_code") or message.get("radio_code") or message.get("action"))
    kind = str(message.get("kind") or "")
    action = str(message.get("action") or "").upper()
    if kind in ("damage", "track") or action == "BOX" or code in CRITICAL_CODES or code.startswith("repair"):
        return {"play": True, "reason": "critical"}
    if code not in BEHIND_CODES and code not in AHEAD_CODES:
        return {"play": True, "reason": "not_context_sensitive"}
    if not isinstance(telemetry, dict) or not telemetry:
        return {"play": True, "reason": "telemetry_unavailable"}
    live_pos = _live_position(telemetry)
    try:
        was = int(context.get("position")) if context.get("position") not in (None, "") else None
    except (TypeError, ValueError):
        was = None
    if was is not None and live_pos is not None and live_pos != was:
        return {"play": False, "reason": "position_changed"}
    from telemetry.radio_importance import gap_behind_ms

    behind = gap_behind_ms(telemetry)
    ahead = _live_ahead_ms(telemetry)
    if obvious_battle(code, ahead, behind):
        return {"play": False, "reason": "active_battle"}
    try:
        stored = float(context.get("gap_behind_ms") if code in BEHIND_CODES else context.get("gap_ahead_ms"))
    except (TypeError, ValueError):
        stored = None
    live = behind if code in BEHIND_CODES else ahead
    if stored is not None and live is not None and live > stored + 400:
        return {"play": False, "reason": "gap_no_longer_closing"}
    return {"play": True, "reason": "still_relevant"}
