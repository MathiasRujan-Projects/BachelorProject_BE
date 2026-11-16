"""Green-flag radio for the competitive pit window."""
from __future__ import annotations

from typing import Any, Optional

APPROACH_LEAD_LAPS = 3

VISUAL_TYRE = {16: "softs", 17: "mediums", 18: "hards", 7: "inters", 8: "wets"}
COMPOUND_INDEX = {name: i for i, name in enumerate(("softs", "mediums", "hards", "inters", "wets"))}


def tyre_label(visual_compound: Any) -> Optional[str]:
    try:
        return VISUAL_TYRE.get(int(visual_compound))
    except (TypeError, ValueError):
        return None


def contiguous_band(laps: list[int], target: Optional[int]) -> Optional[tuple[int, int]]:
    ordered = sorted({int(lap) for lap in laps})
    if not ordered:
        return None
    if target is None or int(target) not in ordered:
        return ordered[0], ordered[-1]
    anchor = ordered.index(int(target))
    lo = hi = anchor
    while lo > 0 and ordered[lo - 1] == ordered[lo] - 1:
        lo -= 1
    while hi + 1 < len(ordered) and ordered[hi + 1] == ordered[hi] + 1:
        hi += 1
    return ordered[lo], ordered[hi]


def _window_from_strategy(strategy: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not isinstance(strategy, dict) or not strategy.get("available"):
        return None
    raw = strategy.get("pit_window")
    if not isinstance(raw, dict):
        return None
    try:
        first = int(raw["first_lap"])
        last = int(raw["last_lap"])
    except (KeyError, TypeError, ValueError):
        return None
    if first > last:
        return None
    laps = raw.get("laps")
    if isinstance(laps, list) and laps:
        try:
            parsed = [int(lap) for lap in laps]
        except (TypeError, ValueError):
            parsed = list(range(first, last + 1))
    else:
        parsed = list(range(first, last + 1))
    target = strategy.get("target_lap")
    try:
        target_i = int(target) if target is not None else None
    except (TypeError, ValueError):
        target_i = None
    band = contiguous_band(parsed, target_i)
    if band is None:
        return None
    compound = strategy.get("recommended_tyre")
    if compound not in COMPOUND_INDEX:
        compound = None
    return {
        "first": band[0],
        "last": band[1],
        "target": target_i if target_i is not None else band[0],
        "compound": compound,
        "compound_index": None if compound is None else COMPOUND_INDEX[compound],
    }


def _phase(live_lap: int, window: dict[str, Any]) -> str:
    first, last, target = window["first"], window["last"], window["target"]
    if live_lap < first:
        return "approaching"
    if live_lap > last:
        return "expired"
    if live_lap == target:
        return "target"
    if live_lap == last:
        return "closing"
    return "open"


def _degenerate_one_lap_band(window: dict[str, Any]) -> bool:
    try:
        return int(window["first"]) == int(window["last"])
    except (KeyError, TypeError, ValueError):
        return False


def _little_shift(old: dict[str, Any], window: dict[str, Any]) -> bool:
    if old.get("first") is None:
        return False
    try:
        return (
            abs(int(window["first"]) - int(old["first"])) <= 1
            and abs(int(window["last"]) - int(old["last"])) <= 1
            and abs(int(window["target"]) - int(old.get("target") or 0)) <= 1
            and window.get("compound") == old.get("compound")
        )
    except (TypeError, ValueError):
        return False


def _line(phase: str, window: Optional[dict[str, Any]]) -> str:
    window = window or {}
    first, last, target = window.get("first"), window.get("last"), window.get("target")
    compound = window.get("compound")
    tyre = f" {compound[:1].upper()}{compound[1:]}." if compound else ""
    if phase == "approaching":
        return f"Pit window approaching. Opens lap {first}. Closes lap {last}. Box on lap {target}."
    if phase == "open":
        return f"Pit window open. Box on lap {target}.{tyre} Box when ready."
    if phase == "target":
        return f"Box on lap {target}. We can stop this lap.{tyre}"
    if phase == "closing":
        return "Pit window closing. One lap remaining. Recommend boxing soon."
    if phase == "expired":
        return "Pit window closed. Recalculating strategy. Stand by."
    if phase == "staying_out":
        return "Understood, staying out. We'll update the strategy."
    if phase == "strategy_update":
        return f"Strategy update. Box on lap {target}.{tyre}"
    return ""


def _window_fp(window: dict[str, Any]) -> tuple[int, int, int]:
    return (int(window["first"]), int(window["last"]), int(window["target"]))


def _approaching_allowed(live_lap: int, window: dict[str, Any]) -> bool:
    try:
        first = int(window["first"])
    except (KeyError, TypeError, ValueError):
        return False
    return first < live_lap + APPROACH_LEAD_LAPS


def clear_post_stop_window_state(state: Optional[dict[str, Any]]) -> dict[str, Any]:
    previous = dict(state) if isinstance(state, dict) else {}
    previous.pop("post_stop_next_window", None)
    return previous


def arm_post_stop_next_window(state: Optional[dict[str, Any]], *, live_lap: int) -> dict[str, Any]:
    previous = dict(state) if isinstance(state, dict) else {}
    previous.pop("post_stop_next_window", None)
    previous.pop("approaching_fp", None)
    previous["post_stop_next_window"] = {"suppress_target_until_live": int(live_lap) + 2}
    return previous


def reset_window_radio_after_stop(state: Optional[dict[str, Any]], *, live_lap: int) -> dict[str, Any]:
    previous = clear_post_stop_window_state(state)
    for key in ("post_pit_cooldown_until", "approaching_fp", "announced", "said_stay"):
        previous.pop(key, None)
    return arm_post_stop_next_window(previous, live_lap=live_lap)


def mark_stop_for_approach_gate(state: Optional[dict[str, Any]], *, live_lap: int) -> dict[str, Any]:
    return arm_post_stop_next_window(state, live_lap=live_lap)


def advance_window_radio(
    state: Optional[dict[str, Any]],
    *,
    strategy: Optional[dict[str, Any]],
    live_lap: int,
    pitted: bool,
) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    previous = state if isinstance(state, dict) else {}
    if pitted:
        return None, {}
    reason = str(strategy.get("call_reason") or "") if isinstance(strategy, dict) else ""
    urgent = bool(
        isinstance(strategy, dict)
        and (
            reason in ("mandatory", "only_option")
            or (strategy.get("mandatory_stop") and reason == "window_closing")
        )
    )
    if urgent:
        return None, previous
    window = _window_from_strategy(strategy)
    if window is None:
        if (
            previous.get("announced") != "expired"
            and previous.get("first") is not None
            and live_lap > int(previous.get("last") or 0)
        ):
            return {"phase": "expired", "line": _line("expired", window or previous), "window": None}, {}
        return None, previous
    phase = _phase(live_lap, window)
    announced = previous.get("announced")
    post_stop_scope = previous.get("post_stop_next_window")
    post_stop_scope = post_stop_scope if isinstance(post_stop_scope, dict) else None
    phase5_box = bool(
        isinstance(strategy, dict)
        and strategy.get("available")
        and str(strategy.get("call") or "").upper() == "BOX"
    )
    stayed = (
        not phase5_box
        and announced in ("target", "closing")
        and previous.get("target") is not None
        and live_lap > int(previous["target"])
        and not previous.get("said_stay")
    )
    event_phase: Optional[str] = None
    if stayed:
        event_phase = "staying_out"
    elif phase == "target" and announced == "target" and _degenerate_one_lap_band(window):
        event_phase = None
    elif announced == phase and _little_shift(previous, window):
        event_phase = None
    elif announced and announced not in ("expired", "staying_out") and announced == phase and not _little_shift(previous, window):
        event_phase = "strategy_update"
    elif post_stop_scope is not None and phase == "approaching" and announced != phase:
        if _approaching_allowed(live_lap, window) and post_stop_scope.get("approaching_fp") != _window_fp(window):
            event_phase = "approaching"
    elif post_stop_scope is not None and phase == "approaching" and announced == phase:
        event_phase = None
    elif announced != phase:
        event_phase = phase
    silent_target = False
    if post_stop_scope is not None and event_phase == "target":
        if live_lap <= int(post_stop_scope.get("suppress_target_until_live") or 0):
            silent_target = True
            event_phase = None
    remembered = phase if event_phase == "strategy_update" else (event_phase or announced)
    if silent_target and phase == "target":
        remembered = "target"
    new_state = {
        "first": window["first"],
        "last": window["last"],
        "target": window["target"],
        "compound": window.get("compound"),
        "compound_index": window.get("compound_index"),
        "announced": remembered,
        "said_stay": bool(stayed or previous.get("said_stay")),
    }
    next_scope = dict(post_stop_scope) if post_stop_scope else None
    if event_phase == "open" and next_scope is not None:
        if live_lap >= int(next_scope.get("suppress_target_until_live", 0)):
            next_scope = None
    elif next_scope is not None and event_phase == "approaching":
        next_scope["approaching_fp"] = _window_fp(window)
    if next_scope is not None:
        new_state["post_stop_next_window"] = next_scope
    if event_phase is None:
        return None, new_state
    if event_phase == "expired":
        return {"phase": "expired", "line": _line("expired", window), "window": None}, {}
    return {"phase": event_phase, "line": _line(event_phase, window), "window": window}, new_state