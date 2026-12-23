"""Green-flag radio for the competitive pit window.

The window is the simulator's existing near-tie band: every feasible stop lap
whose predicted cost is within the calibrated uncertainty of the best lap.
Nothing here refits a model or invents a cost cutoff. The driver chooses the
stop inside that band. Mandatory stops, damage and race-control calls stay
urgent and are not announced from here.
"""
from __future__ import annotations

import os
from typing import Any, Optional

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
COMPOUND_STABLE_LAPS = 2
PLAN_COMMIT_LAPS = max(1, int(os.getenv("F1_PIT_WINDOW_PLAN_COMMIT_LAPS", "3") or "3"))
MEANINGFUL_STOP_LAP_SHIFT = max(1, int(os.getenv("F1_PIT_WINDOW_STOP_SHIFT_LAPS", "2") or "2"))


def _int_lap(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def operational_stop_lap(strategy: Optional[dict[str, Any]], *, live_lap: Optional[int] = None) -> Optional[int]:
    """Phase 5 plan stop lap — not the optimiser's inner ``target_lap`` alone."""
    if not isinstance(strategy, dict):
        return None
    stops = strategy.get("stops")
    if live_lap is not None and isinstance(stops, list):
        from telemetry.strategy_stops import upcoming_stops

        filtered = upcoming_stops(stops, int(live_lap))
        if filtered:
            stops = filtered
    if isinstance(stops, list) and stops:
        head = stops[0]
        if isinstance(head, dict):
            lap = _int_lap(head.get("lap"))
            if lap is not None:
                return lap
    return _int_lap(strategy.get("target_lap"))


def operational_compound(strategy: Optional[dict[str, Any]]) -> Optional[str]:
    if not isinstance(strategy, dict):
        return None
    compound = strategy.get("recommended_tyre")
    if compound in COMPOUND_INDEX:
        return str(compound)
    name = strategy.get("recommended_compound")
    if isinstance(name, str):
        from telemetry.driver_tyre_speech import session_compound_slot

        slot = session_compound_slot(strategy, c_label=name.strip())
        if slot in COMPOUND_INDEX:
            return slot
    stops = strategy.get("stops")
    if isinstance(stops, list) and stops:
        head = stops[0]
        if isinstance(head, dict):
            from telemetry.driver_tyre_speech import session_compound_slot

            code = head.get("compound")
            try:
                actual = int(code) if code is not None else None
            except (TypeError, ValueError):
                actual = None
            spoken = head.get("compound_name")
            slot = session_compound_slot(
                strategy,
                actual=actual,
                c_label=str(spoken or "") if isinstance(spoken, str) else None,
            )
            if slot in COMPOUND_INDEX:
                return slot
            if isinstance(spoken, str) and spoken.lower() in COMPOUND_INDEX:
                return spoken.lower()
    return None


def _skip_auto_staying_out(
    strategy: Optional[dict[str, Any]],
    live_lap: int,
    previous: dict[str, Any],
) -> bool:
    """Do not say the driver stayed out before the spoken target lap or while still before a planned stop."""
    if not isinstance(strategy, dict):
        return True
    if str(strategy.get("call") or "").upper() == "BOX":
        return True
    prev_target = _int_lap(previous.get("target"))
    if prev_target is not None and int(live_lap) <= int(prev_target):
        stop = operational_stop_lap(strategy)
        if stop is not None and int(live_lap) < int(stop):
            return True
    return False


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
    stop_lap = operational_stop_lap(strategy)
    band_anchor = stop_lap
    if band_anchor is None:
        band_anchor = _int_lap(strategy.get("target_lap"))
    band = contiguous_band(parsed, band_anchor)
    if band is None:
        return None
    compound = operational_compound(strategy)
    spoken_stop = stop_lap if stop_lap is not None else band_anchor
    if spoken_stop is None:
        spoken_stop = band[0]
    return {
        "first": band[0],
        "last": band[1],
        "target": int(spoken_stop),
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


def _plan_fingerprint(
    strategy: Optional[dict[str, Any]],
    window: dict[str, Any],
) -> tuple[Any, ...]:
    stop = operational_stop_lap(strategy) if isinstance(strategy, dict) else None
    compound = window.get("compound")
    stops = strategy.get("stops") if isinstance(strategy, dict) else None
    stop_count = len(stops) if isinstance(stops, list) else 0
    wing = bool(strategy.get("repair_front_wing")) if isinstance(strategy, dict) else False
    return (stop, compound, stop_count, wing)


def _meaningful_plan_change(old_fp: tuple[Any, ...], new_fp: tuple[Any, ...]) -> bool:
    if old_fp == new_fp:
        return False
    old_stop, old_compound, old_count, old_wing = old_fp
    new_stop, new_compound, new_count, new_wing = new_fp
    if new_count != old_count:
        # Fewer remaining stops after a pit is covered by strategy:new_plan at exit / lap stop.
        try:
            old_n = int(old_count) if old_count is not None else None
            new_n = int(new_count) if new_count is not None else None
        except (TypeError, ValueError):
            old_n, new_n = None, None
        if old_n is not None and new_n is not None and new_n < old_n:
            return False
        return True
    if new_compound != old_compound:
        return True
    if new_wing and not old_wing:
        return True
    if old_stop is None or new_stop is None:
        return new_stop != old_stop
    return abs(int(new_stop) - int(old_stop)) >= MEANINGFUL_STOP_LAP_SHIFT


def _plan_update_reason(old_fp: tuple[Any, ...], new_fp: tuple[Any, ...]) -> str:
    if old_fp == new_fp:
        return ""
    _, old_compound, old_count, old_wing = old_fp
    _, new_compound, new_count, new_wing = new_fp
    if new_count != old_count:
        return "Stop count revised."
    if new_compound != old_compound:
        return "Tyre call changed."
    if new_wing and not old_wing:
        return "Wing repair added."
    old_stop, _, _, _ = old_fp
    new_stop, _, _, _ = new_fp
    if old_stop is not None and new_stop is not None and int(new_stop) != int(old_stop):
        return "Stop lap moved."
    return "Plan revised."


def _hard_plan_reannounce(strategy: Optional[dict[str, Any]], old_fp: tuple[Any, ...], new_fp: tuple[Any, ...]) -> bool:
    if not isinstance(strategy, dict):
        return False
    _, _, _, old_wing = old_fp
    _, _, _, new_wing = new_fp
    if new_wing and not old_wing:
        return True
    reason = str(strategy.get("call_reason") or "")
    return reason in ("damage", "mandatory", "only_option", "wet_crossover", "window_closing")


def _little_shift(old: dict[str, Any], window: dict[str, Any]) -> bool:
    if old.get("first") is None:
        return False
    try:
        return (
            abs(int(window["first"]) - int(old["first"])) <= 1
            and abs(int(window["last"]) - int(old["last"])) <= 1
            and abs(int(window["target"]) - int(old.get("target") or 0)) <= 1
        )
    except (TypeError, ValueError):
        return False


def _wing_suffix(strategy: Optional[dict[str, Any]]) -> str:
    if not isinstance(strategy, dict):
        return ""
    if strategy.get("repair_front_wing"):
        return " New front wing."
    plan = strategy.get("plan") if isinstance(strategy.get("plan"), dict) else {}
    if plan.get("repair_front_wing"):
        return " New front wing."
    return ""


def _line(
    phase: str,
    window: Optional[dict[str, Any]],
    *,
    strategy: Optional[dict[str, Any]] = None,
    update_reason: str = "",
) -> str:
    window = window or {}
    first, last, target = window.get("first"), window.get("last"), window.get("target")
    compound = window.get("compound")
    tyre = f" {compound}." if compound else ""
    wing = _wing_suffix(strategy)
    if phase == "approaching":
        return f"Pit window approaching. Opens lap {first}. Closes lap {last}. Box on lap {target}."
    if phase == "open":
        return f"Pit window open. Box on lap {target}.{tyre} Box when ready."
    if phase == "target":
        return f"Box on lap {target}. We can stop this lap.{tyre}{wing}"
    if phase == "closing":
        return "Pit window closing. One lap remaining. Recommend boxing soon."
    if phase == "expired":
        return "Pit window closed. Recalculating strategy. Stand by."
    if phase == "staying_out":
        return "Understood, staying out. We'll update the strategy."
    if phase == "strategy_update":
        reason = f" {update_reason.strip()}" if update_reason else ""
        return f"Strategy update.{reason} Box on lap {target}.{tyre}"
    return ""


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
        return None, {}
    reason = str(strategy.get("call_reason") or "") if isinstance(strategy, dict) else ""
    urgent = bool(
        isinstance(strategy, dict)
        and (
            reason in ("mandatory", "only_option", "wet_crossover")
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
            return {
                "phase": "expired",
                "line": _line("expired", window or previous, strategy=strategy),
                "window": None,
            }, {}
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
        and not _skip_auto_staying_out(strategy, live_lap, previous)
    )
    raw_event_phase: Optional[str] = None
    event_phase: Optional[str] = None
    update_reason = ""
    if stayed:
        event_phase = "staying_out"
    elif phase == "target" and announced == "target" and _degenerate_one_lap_band(window):
        # A one-lap band that walks with the live lap is the same urgency spell.
        # A wider band, a compound change, or a real target move still falls through.
        event_phase = None
    elif announced == phase and _little_shift(previous, window):
        if window.get("compound") != previous.get("compound"):
            try:
                stable = int(previous.get("compound_stable") or 0) + 1
            except (TypeError, ValueError):
                stable = 1
            event_phase = "strategy_update" if stable >= COMPOUND_STABLE_LAPS else None
        else:
            event_phase = None
    elif announced and announced not in ("expired", "staying_out") and announced == phase and not _little_shift(previous, window):
        event_phase = "strategy_update"
    elif announced != phase:
        event_phase = phase
    raw_event_phase = event_phase

    new_fp = _plan_fingerprint(strategy, window)
    committed_fp = tuple(previous.get("plan_fp") or ())
    if not committed_fp:
        committed_fp = (
            previous.get("target"),
            previous.get("compound"),
            previous.get("stop_count"),
            bool(previous.get("repair_front_wing")),
        )
    pending_fp = tuple(previous.get("pending_fp") or new_fp)
    try:
        pending_stable = int(previous.get("pending_stable") or 0)
    except (TypeError, ValueError):
        pending_stable = 0
    if new_fp != pending_fp:
        pending_fp = new_fp
        pending_stable = 1
    else:
        pending_stable += 1

    if event_phase == "strategy_update":
        if not _meaningful_plan_change(committed_fp, new_fp):
            event_phase = None
        elif pending_stable < PLAN_COMMIT_LAPS and not _hard_plan_reannounce(strategy, committed_fp, new_fp):
            event_phase = None
        else:
            update_reason = _plan_update_reason(committed_fp, new_fp)

    # A strategy update is news about the phase we are already in. Remember that
    # phase, otherwise the next lap hears the same window a second time.
    remembered = phase if event_phase == "strategy_update" else (event_phase or announced)
    compound_stable = previous.get("compound_stable", 0)
    if window.get("compound") != previous.get("compound"):
        try:
            compound_stable = int(compound_stable or 0) + 1
        except (TypeError, ValueError):
            compound_stable = 1
    else:
        compound_stable = 0
    plan_fp_out = list(committed_fp)
    stop_count = new_fp[2] if len(new_fp) > 2 else 0
    if event_phase is not None:
        plan_fp_out = list(new_fp)
    hold_prior_window = raw_event_phase == "strategy_update" and event_phase is None
    new_state = {
        "first": previous.get("first", window["first"]) if hold_prior_window else window["first"],
        "last": previous.get("last", window["last"]) if hold_prior_window else window["last"],
        "target": previous.get("target", window["target"]) if hold_prior_window else window["target"],
        "compound": previous.get("compound", window.get("compound")) if hold_prior_window else window.get("compound"),
        "compound_index": previous.get("compound_index", window.get("compound_index"))
        if hold_prior_window
        else window.get("compound_index"),
        "announced": remembered,
        "said_stay": bool(stayed or previous.get("said_stay")),
        "compound_stable": compound_stable,
        "plan_fp": plan_fp_out,
        "pending_fp": list(pending_fp),
        "pending_stable": pending_stable,
        "stop_count": stop_count,
        "repair_front_wing": bool(new_fp[3]) if len(new_fp) > 3 else False,
    }
    if event_phase is None:
        return None, new_state
    if event_phase == "expired":
        return {"phase": "expired", "line": _line("expired", window, strategy=strategy), "window": None}, {}
    return {
        "phase": event_phase,
        "line": _line(event_phase, window, strategy=strategy, update_reason=update_reason),
        "window": window,
    }, new_state
