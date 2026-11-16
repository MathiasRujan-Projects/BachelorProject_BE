"""Green-flag radio for the competitive pit window.

The window is the simulator's existing near-tie band: every feasible stop lap
whose predicted cost is within the calibrated uncertainty of the best lap.
Nothing here refits a model or invents a cost cutoff. The driver chooses the
stop inside that band. Mandatory stops, damage and race-control calls stay
urgent and are not announced from here.
"""
from __future__ import annotations

from typing import Any, Optional

# Same lead band as ``race_brief.plan_radio`` (pit_window_far when first >= live + LEAD).
APPROACH_LEAD_LAPS = 3

# Spoken names for the compounds a race actually nominates. The index matches
# the recorded fragments. Visual codes are the game's own labels, checked
# across the stored F1 26 races: 16 soft, 17 medium, 18 hard, 7 inter, 8 wet.
VISUAL_TYRE = {
    16: "softs",
    17: "mediums",
    18: "hards",
    7: "inters",
    8: "wets",
}
COMPOUND_INDEX = {name: i for i, name in enumerate(("softs", "mediums", "hards", "inters", "wets"))}


def tyre_label(visual_compound: Any) -> Optional[str]:
    """Softs, mediums, hards, inters or wets. None when the game did not label it."""
    try:
        return VISUAL_TYRE.get(int(visual_compound))
    except (TypeError, ValueError):
        return None


def contiguous_band(laps: list[int], target: Optional[int]) -> Optional[tuple[int, int]]:
    """Earliest and latest lap of the uninterrupted run that contains the target.

    A hole in the feasible set is not spoken as a lap the driver may use.
    """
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


def mark_stop_for_approach_gate(state: Optional[dict[str, Any]], *, live_lap: int) -> dict[str, Any]:
    """Record a tyre stop for post-stop approaching gating without clearing phase memory."""
    previous = dict(state) if isinstance(state, dict) else {}
    previous["last_stop_live_lap"] = int(live_lap)
    return previous


def reset_window_radio_after_stop(state: Optional[dict[str, Any]], *, live_lap: int) -> dict[str, Any]:
    """After a real stop: clear phase memory so the next window can announce in order."""
    previous = dict(state) if isinstance(state, dict) else {}
    for key in ("post_pit_cooldown_until", "approaching_fp", "announced", "said_stay"):
        previous.pop(key, None)
    previous["last_stop_live_lap"] = int(live_lap)
    return previous


def advance_window_radio(
    state: Optional[dict[str, Any]],
    *,
    strategy: Optional[dict[str, Any]],
    live_lap: int,
    pitted: bool,
) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    """One announcement for this completed lap, and the state to store.

    A window that moves by a single lap is not announced again. Staying past
    the target drops that target: the next calculation replaces it.
    """
    previous = state if isinstance(state, dict) else {}
    if pitted:
        return None, mark_stop_for_approach_gate({}, live_lap=live_lap)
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
    approaching_fp: Optional[tuple[int, int, int]] = None
    if stayed:
        event_phase = "staying_out"
    elif phase == "target" and announced == "target" and _degenerate_one_lap_band(window):
        # A one-lap band that walks with the live lap is the same urgency spell.
        # A wider band, a compound change, or a real target move still falls through.
        event_phase = None
    elif announced == phase and _little_shift(previous, window):
        event_phase = None
    elif announced and announced not in ("expired", "staying_out") and announced == phase and not _little_shift(previous, window):
        event_phase = "strategy_update"
    elif phase == "approaching" and previous.get("last_stop_live_lap") is not None:
        fp = _window_fp(window)
        if not _approaching_allowed(live_lap, window):
            event_phase = None
        elif previous.get("approaching_fp") == fp:
            event_phase = None
        else:
            event_phase = "approaching"
            approaching_fp = fp
    elif announced != phase:
        event_phase = phase
    # A strategy update is news about the phase we are already in. Remember that
    # phase, otherwise the next lap hears the same window a second time.
    remembered = phase if event_phase == "strategy_update" else (event_phase or announced)
    new_state = {
        "first": window["first"],
        "last": window["last"],
        "target": window["target"],
        "compound": window.get("compound"),
        "compound_index": window.get("compound_index"),
        "announced": remembered,
        "said_stay": bool(stayed or previous.get("said_stay")),
    }
    if approaching_fp is not None:
        new_state["approaching_fp"] = approaching_fp
    if previous.get("last_stop_live_lap") is not None:
        new_state["last_stop_live_lap"] = int(previous["last_stop_live_lap"])
    if event_phase is None:
        return None, new_state
    if event_phase == "expired":
        return {"phase": "expired", "line": _line("expired", window), "window": None}, {}
    return {
        "phase": event_phase,
        "line": _line(event_phase, window),
        "window": window,
    }, new_state
