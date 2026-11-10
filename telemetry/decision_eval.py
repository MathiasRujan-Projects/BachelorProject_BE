"""
PHASE 4 — Post-hoc evaluation.

May read laps > L. The Decision Engine must not import this module
for decisions. Replay calls it only after a decision is recorded.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Optional, Sequence

from telemetry.decision_engine import always_stay_out
from telemetry.race_state import LapSnapshot, is_green_lap


def historical_strategy(current: LapSnapshot, nxt: Optional[LapSnapshot]) -> str:
    """Observed reference only. Never fed to the Decision Engine."""
    if nxt is None:
        return "HISTORICAL_UNKNOWN"
    if nxt.pit_this_lap or nxt.is_inlap:
        return "HISTORICAL_BOX"
    if not is_green_lap(current):
        return "HISTORICAL_NOT_GREEN"
    return "HISTORICAL_STAY_OUT"


def observed_outcome(
    current: LapSnapshot,
    history: Sequence[LapSnapshot],
) -> dict[str, Any]:
    by = {s.lap_number: s for s in history}
    nxt = by.get(current.lap_number + 1)
    nxt2 = by.get(current.lap_number + 2)
    nxt3 = by.get(current.lap_number + 3)
    pit_next_1 = bool(nxt.pit_this_lap) if nxt is not None else None
    pit_next_2 = bool(nxt2.pit_this_lap) if nxt2 is not None else None
    pit_window = None
    if nxt is not None:
        pit_window = bool(
            (nxt.pit_this_lap)
            or (nxt2 is not None and nxt2.pit_this_lap)
            or (nxt3 is not None and nxt3.pit_this_lap)
        )
    pace_delta = None
    if (
        nxt is not None
        and current.lap_time_ms is not None
        and nxt.lap_time_ms is not None
        and is_green_lap(current)
        and is_green_lap(nxt)
    ):
        pace_delta = int(nxt.lap_time_ms) - int(current.lap_time_ms)
    pos_delta = None
    if nxt is not None and current.end_position is not None and nxt.end_position is not None:
        pos_delta = int(current.end_position) - int(nxt.end_position)
    return {
        "next_lap_exists": nxt is not None,
        "next_lap_time_ms": None if nxt is None else nxt.lap_time_ms,
        "next_green": None if nxt is None else is_green_lap(nxt),
        "next_wear_delta": None if nxt is None else nxt.wear_delta_avg,
        "next_fuel_kg": None if nxt is None else nxt.fuel_consumed_kg,
        "next_end_position": None if nxt is None else nxt.end_position,
        "next_pit": pit_next_1,
        "next2_pit": pit_next_2,
        "pit_within_next_3": pit_window,
        "observed_pace_delta_ms": pace_delta,
        "observed_positions_gained_to_next": pos_delta,
        "historical_strategy": historical_strategy(current, nxt),
        "always_stay_out_baseline": always_stay_out(current),
        "note": (
            "observed_positions_gained_to_next is descriptive. "
            "A position gain does not mark the decision as correct."
        ),
    }


def attach_evaluation(
    decision: dict[str, Any],
    current: LapSnapshot,
    history: Sequence[LapSnapshot],
) -> dict[str, Any]:
    """Copy of the decision plus observed future. Does not mutate ``decision``."""
    row = dict(decision)
    row["evaluation"] = observed_outcome(current, history)
    return row


def summarise_replay(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    actions = Counter(r.get("action") for r in rows)
    baseline = Counter(
        (r.get("evaluation") or {}).get("always_stay_out_baseline") for r in rows
    )
    historical = Counter(
        (r.get("evaluation") or {}).get("historical_strategy") for r in rows
    )
    green_rows = [
        r
        for r in rows
        if (r.get("evaluation") or {}).get("always_stay_out_baseline") == "STAY_OUT"
    ]
    box_rows = [r for r in green_rows if r.get("action") == "BOX"]
    hist_box = [
        r for r in green_rows if (r.get("evaluation") or {}).get("historical_strategy") == "HISTORICAL_BOX"
    ]
    box_then_pit = [
        r
        for r in box_rows
        if (r.get("evaluation") or {}).get("pit_within_next_3")
    ]
    stay_then_pit = [
        r
        for r in green_rows
        if r.get("action") != "BOX"
        and (r.get("evaluation") or {}).get("historical_strategy") == "HISTORICAL_BOX"
    ]
    confs = [float(r["confidence"]) for r in rows if r.get("confidence") is not None]
    per_track: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        track = r.get("track") or "?"
        per_track[str(track)][str(r.get("action"))] += 1

    interesting: list[dict[str, Any]] = []
    for r in box_rows[:8]:
        interesting.append(
            {
                "kind": "BOX_issued",
                "track": r.get("track"),
                "lap": r.get("lap_number"),
                "confidence": r.get("confidence"),
                "pit_within_next_3": (r.get("evaluation") or {}).get("pit_within_next_3"),
                "reason": r.get("reason"),
            }
        )
    abs_err: list[tuple[float, dict[str, Any]]] = []
    for r in green_rows:
        pred = (r.get("predictions") or {}).get("next_lap_time_ms")
        actual = (r.get("evaluation") or {}).get("next_lap_time_ms")
        if pred is None or actual is None:
            continue
        if not (r.get("evaluation") or {}).get("next_green"):
            continue
        abs_err.append((abs(float(pred) - float(actual)), r))
    abs_err.sort(key=lambda t: t[0], reverse=True)
    for err, r in abs_err[:5]:
        interesting.append(
            {
                "kind": "large_lap_time_error",
                "track": r.get("track"),
                "lap": r.get("lap_number"),
                "abs_error_ms": err,
                "predicted_ms": (r.get("predictions") or {}).get("next_lap_time_ms"),
                "actual_ms": (r.get("evaluation") or {}).get("next_lap_time_ms"),
            }
        )

    return {
        "n_decisions": len(rows),
        "n_green": len(green_rows),
        "action_counts": dict(actions),
        "always_stay_out_counts": dict(baseline),
        "historical_strategy_counts": dict(historical),
        "green_action_share_not_stay_out": (
            sum(1 for r in green_rows if r.get("action") not in ("STAY_OUT", "NO_ACTION")) / len(green_rows)
            if green_rows
            else 0.0
        ),
        "box_on_green": len(box_rows),
        "historical_box_on_green": len(hist_box),
        "box_and_pit_within_3": len(box_then_pit),
        "non_box_but_historical_box": len(stay_then_pit),
        "mean_confidence": sum(confs) / len(confs) if confs else None,
        "per_track_actions": {k: dict(v) for k, v in sorted(per_track.items())},
        "interesting": interesting,
        "utility_caveat": (
            "Alignment of BOX with a later observed pit is a reference tally, "
            "not a correctness label. Position change is never used as a verdict."
        ),
    }


def ml_error_on_evaluated(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Observed vs predicted on replay rows (LORO models). Descriptive."""
    out: dict[str, Any] = {}
    mapping = {
        "next_lap_time_ms": ("next_lap_time_ms", "next_lap_time_ms"),
        "next_wear_delta": ("next_wear_delta", "next_wear_delta"),
        "next_fuel_kg": ("next_fuel_kg", "next_fuel_kg"),
    }
    for target, (pred_key, obs_key) in mapping.items():
        errs: list[float] = []
        naive_errs: list[float] = []
        for r in rows:
            ev = r.get("evaluation") or {}
            pred = (r.get("predictions") or {}).get(pred_key)
            actual = ev.get(obs_key)
            if pred is None or actual is None:
                continue
            if (r.get("evaluation") or {}).get("always_stay_out_baseline") != "STAY_OUT":
                continue
            if target == "next_lap_time_ms":
                if not ev.get("next_green"):
                    continue
            elif target == "next_wear_delta":
                if not ev.get("next_green"):
                    continue
                if float(actual) < -1.0:
                    continue
            else:
                if not ev.get("next_green"):
                    continue
            if target == "next_lap_time_ms":
                naive = (r.get("predictions") or {}).get("naive_next_lap_time_ms")
            elif target == "next_wear_delta":
                naive = (r.get("predictions") or {}).get("naive_next_wear_delta")
            else:
                naive = (r.get("predictions") or {}).get("naive_next_fuel_kg")
            errs.append(abs(float(pred) - float(actual)))
            if naive is not None:
                naive_errs.append(abs(float(naive) - float(actual)))
        out[target] = {
            "n": len(errs),
            "mae_ridge": sum(errs) / len(errs) if errs else None,
            "mae_naive_previous": sum(naive_errs) / len(naive_errs) if naive_errs else None,
        }
    return out
