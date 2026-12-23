"""Close-battle awareness and opening-lap feedback.

A gap trend is useful while a car is closing from a distance. It is not useful
once the driver is already racing that car: inside the game's DRS window
(about 1.0 s), with DRS open, or just after a one-place change at that range.

The fight starts at ``BATTLE_ENTER_MS`` and is kept until the gap opens past
``BATTLE_EXIT_MS``, so a tenth of noise does not turn the commentary back on.
BOX, damage, fuel, tyre-limit and race-control calls are never dropped here.
"""
from __future__ import annotations

from typing import Any, Optional

# Game DRS detection window (telemetry.fresh_pace.DRS_GAP_MS).
BATTLE_ENTER_MS = 1000.0
# Leave the fight only after the gap is clearly back out of DRS range.
BATTLE_EXIT_MS = 1500.0
# A place change at this range is a fight even if the gap has not crossed 1.0 s.
SWAP_LAPS = 2

# Older name. The fight is the DRS window above, not only an alongside car.
ACTIVE_BATTLE_MS = BATTLE_ENTER_MS
BEHIND_CODES = frozenset({"behind_close", "behind_gain", "defend"})
AHEAD_CODES = frozenset({"attack", "ahead_close"})
CRITICAL_CODES = frozenset({"box", "fuel_critical", "repair"})
GAP_COMMENTARY = BEHIND_CODES | AHEAD_CODES


def _code(value: Any) -> str:
    return str(value or "").split(":", 1)[0]


def _gap(value: Any) -> Optional[float]:
    try:
        gap = float(value)
    except (TypeError, ValueError):
        return None
    if gap <= 0:
        return None
    return gap


def _position(value: Any) -> Optional[int]:
    try:
        pos = int(value)
    except (TypeError, ValueError):
        return None
    return pos if pos >= 1 else None


def empty_battle() -> dict[str, Any]:
    return {
        "ahead": False,
        "behind": False,
        "position": None,
        "last_swap_lap": None,
        "last_swap_delta": None,
    }


def _recent_swap(battle: dict[str, Any], lap: Optional[int], *, gained_place: bool) -> bool:
    if lap is None:
        return False
    try:
        age = int(lap) - int(battle.get("last_swap_lap"))
        delta = int(battle.get("last_swap_delta"))
    except (TypeError, ValueError):
        return False
    # Several places is a stop or a start, not a wheel-to-wheel swap.
    if age < 0 or age > SWAP_LAPS or abs(delta) != 1:
        return False
    return delta < 0 if gained_place else delta > 0


def _engaged(was_on: bool, gap: Optional[float], *, extra: bool) -> bool:
    """Enter at 1.0 s. Stay, or enter on a swap / open DRS, out to 1.5 s."""
    if gap is None:
        return False
    if gap <= BATTLE_ENTER_MS:
        return True
    if (was_on or extra) and gap <= BATTLE_EXIT_MS:
        return True
    return False


def update_battle(
    previous: Any,
    *,
    lap: int,
    position: Optional[int],
    gap_ahead_ms: Optional[float],
    gap_behind_ms: Optional[float],
    drs_ahead: bool = False,
) -> dict[str, Any]:
    """Next battle flags from this lap. A missing gap does not invent a fight."""
    prev = previous if isinstance(previous, dict) else empty_battle()
    try:
        lap_n: Optional[int] = int(lap)
    except (TypeError, ValueError):
        lap_n = None
    prev_pos = _position(prev.get("position"))
    pos = _position(position)
    if pos is None:
        pos = prev_pos
    state = empty_battle()
    state["position"] = pos
    state["last_swap_lap"] = prev.get("last_swap_lap")
    state["last_swap_delta"] = prev.get("last_swap_delta")
    if prev_pos is not None and pos is not None and pos != prev_pos and lap_n is not None:
        state["last_swap_lap"] = lap_n
        state["last_swap_delta"] = pos - prev_pos
    ahead_gap = _gap(gap_ahead_ms)
    behind_gap = _gap(gap_behind_ms)
    state["ahead"] = _engaged(
        bool(prev.get("ahead")),
        ahead_gap,
        extra=_recent_swap(state, lap_n, gained_place=False) or bool(drs_ahead),
    )
    state["behind"] = _engaged(
        bool(prev.get("behind")),
        behind_gap,
        extra=_recent_swap(state, lap_n, gained_place=True),
    )
    return state


def _side_active(gap: Optional[float], battle: Optional[dict[str, Any]], side: str) -> bool:
    if gap is not None and gap <= BATTLE_ENTER_MS:
        return True
    if not isinstance(battle, dict) or not battle.get(side):
        return False
    if gap is None:
        return True
    return gap <= BATTLE_EXIT_MS


def obvious_battle(
    code: Any,
    gap_ahead_ms: Optional[float],
    gap_behind_ms: Optional[float],
    battle: Any = None,
) -> bool:
    """True when the line would describe a fight the driver can already see.

    ``battle`` carries hysteresis. Without it, only a gap inside the DRS
    window (``BATTLE_ENTER_MS``) counts, which is what a single sample can know.
    """
    name = _code(code)
    if name not in GAP_COMMENTARY:
        return False
    state = battle if isinstance(battle, dict) else None
    if name in BEHIND_CODES:
        return _side_active(_gap(gap_behind_ms), state, "behind")
    return _side_active(_gap(gap_ahead_ms), state, "ahead")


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
        number = _position(raw)
        if number is not None:
            return number
    return None


def _live_ahead_ms(telemetry: Optional[dict[str, Any]]) -> Optional[float]:
    if not isinstance(telemetry, dict):
        return None
    race = telemetry.get("race_state") if isinstance(telemetry.get("race_state"), dict) else {}
    return _gap(race.get("delta_to_car_in_front"))


def _drs_open(telemetry: Optional[dict[str, Any]]) -> bool:
    """Player DRS flag from the live snapshot. Missing data is not DRS."""
    if not isinstance(telemetry, dict):
        return False

    def _on(value: Any) -> bool:
        try:
            return int(value) == 1
        except (TypeError, ValueError):
            return False

    inputs = telemetry.get("driver_inputs")
    if isinstance(inputs, dict) and _on(inputs.get("drs")):
        return True
    rows = telemetry.get("cars_telemetry")
    if not isinstance(rows, list):
        return False
    try:
        index = int(telemetry.get("player_car_index") or 0)
    except (TypeError, ValueError):
        index = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            if int(row.get("index")) != index:
                continue
        except (TypeError, ValueError):
            continue
        return _on(row.get("drs"))
    return False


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
    if code not in GAP_COMMENTARY:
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
    # One live sample has no hysteresis memory. DRS open is enough to know
    # the car ahead is already the fight, out to the exit gap.
    battle = {"ahead": True} if _drs_open(telemetry) else None
    if obvious_battle(code, ahead, behind, battle):
        return {"play": False, "reason": "active_battle"}
    try:
        stored = float(context.get("gap_behind_ms") if code in BEHIND_CODES else context.get("gap_ahead_ms"))
    except (TypeError, ValueError):
        stored = None
    live = behind if code in BEHIND_CODES else ahead
    if stored is not None and live is not None and live > stored + 400:
        return {"play": False, "reason": "gap_no_longer_closing"}
    return {"play": True, "reason": "still_relevant"}
