"""Shadow undercut and overcut comparison. Does not choose BOX or speak on the radio.

The horizon is long enough that the latest pit candidate still has two racing
laps after the stop, when the race distance allows it. A three-lap window is
not used when eight laps remain, because that window ends on the late stop.

An undercut requires the player to stop before the rival, to be faster than
staying out, and to be ahead of the rival on that scenario. If a faster
unmeasured rival fresh pace, or the pit-loss band, removes that result, the
call is insufficient_evidence rather than a confident undercut.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from telemetry.pit_rejoin_shadow import SENSITIVITY_S, predict_rejoin

SCHEMA = "opponent_strategy_shadow_v1"
POST_PIT_LAPS = 2
OFFSETS = (1, 2, 3)
NEAR_TIE_MS = 500
USABLE = frozenset({"observed_udp", "simulated_observed"})


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def comparison_window(completed: int, total: int) -> tuple[Optional[int], List[int], str]:
    """One horizon for every candidate. Latest stop still has two laps on new tyres when it fits."""
    remaining = total - completed
    if remaining < 1 + POST_PIT_LAPS:
        return None, [], "not_enough_laps"
    if remaining >= 8:
        horizon = 8
    elif remaining >= 5:
        horizon = remaining
    else:
        horizon = remaining
    offsets = [k for k in OFFSETS if k + POST_PIT_LAPS <= horizon and completed + k < total]
    if not offsets:
        return None, [], "not_enough_laps"
    label = "full" if offsets == [1, 2, 3] and horizon >= 5 else "partial"
    return horizon, offsets, label


def _car_at(snapshot: Mapping[str, Any], position: int) -> Optional[Dict[str, Any]]:
    found = [c for c in snapshot.get("opponents") or [] if _int(c.get("position")) == position]
    return found[0] if len(found) == 1 else None


def _window_ms(
    *,
    entry: Optional[int],
    completed: int,
    horizon: int,
    current_ms: float,
    fresh_ms: float,
    deg_ms: float,
    pit_ms: float,
) -> float:
    total = 0.0
    paid = False
    for k in range(1, horizon + 1):
        lap_no = completed + k
        age = k - 1
        if entry is not None and lap_no == entry:
            total += current_ms + deg_ms * age + pit_ms
            paid = True
        elif paid:
            stint_age = lap_no - int(entry) - 1
            total += fresh_ms + deg_ms * max(0, stint_age)
        else:
            total += current_ms + deg_ms * age
    return total


def _rival_fresh_ms(last_ms: float, tyre_age: Optional[int], deg_ms: float) -> Optional[float]:
    """Age reset using the forecast slope. Not an opponent-specific fit."""
    if tyre_age is None or deg_ms <= 0:
        return None
    return max(1.0, last_ms - deg_ms * int(tyre_age))


def _call_from_kinds(kinds: List[str], timing_only: bool) -> tuple[str, str]:
    if any(k == "plausible_positional_undercut" for k in kinds):
        return "undercut_opportunity", "plausible_positional_undercut"
    if any(k == "plausible_positional_overcut" for k in kinds):
        return "overcut_opportunity", "plausible_positional_overcut"
    if kinds and all(k == "near_tie" for k in kinds):
        return "near_tie", "near_tie"
    if timing_only:
        return "hold_strategy", "pit_timing_advantage"
    return "hold_strategy", "no_positional_pass"


def _score(
    *,
    completed: int,
    horizon: int,
    offsets: List[int],
    role: str,
    gap_ms: float,
    current_ms: float,
    fresh_ms: float,
    deg_ms: float,
    pit_ms: float,
    rival_current_ms: float,
    rival_fresh_ms: float,
    snapshot: Mapping[str, Any],
    pit_loss_s: float,
    pit_loss_evidence: Optional[Mapping[str, Any]],
) -> Dict[str, Any]:
    baseline = _window_ms(
        entry=None, completed=completed, horizon=horizon,
        current_ms=current_ms, fresh_ms=fresh_ms, deg_ms=deg_ms, pit_ms=pit_ms,
    )
    rival_entry = {"stays_out": None, "pits_next_lap": completed + 1, "pits_in_two_laps": completed + 2}
    candidates = []
    kinds: List[str] = []
    timing_only = False
    for offset in offsets:
        entry = completed + offset
        player_ms = _window_ms(
            entry=entry, completed=completed, horizon=horizon,
            current_ms=current_ms, fresh_ms=fresh_ms, deg_ms=deg_ms, pit_ms=pit_ms,
        )
        rejoin = predict_rejoin(
            snapshot, pit_entry_lap=entry, pit_loss_s=pit_loss_s, pit_loss_evidence=pit_loss_evidence
        )
        rows = []
        for name, rival_stop in rival_entry.items():
            rival_ms = _window_ms(
                entry=rival_stop, completed=completed, horizon=horizon,
                current_ms=rival_current_ms, fresh_ms=rival_fresh_ms, deg_ms=0.0, pit_ms=pit_ms,
            )
            end_gap = gap_ms + player_ms - rival_ms
            kind = "still_behind"
            if abs(end_gap) <= NEAR_TIE_MS:
                kind = "near_tie"
            elif (
                role == "car_ahead"
                and end_gap < 0
                and player_ms < baseline
                and (rival_stop is None or entry < rival_stop)
            ):
                kind = "plausible_positional_undercut"
            elif role == "car_behind" and end_gap < 0 and rival_stop is not None and entry > rival_stop:
                kind = "plausible_positional_overcut"
            elif player_ms + 1 < baseline and end_gap >= 0:
                kind = "pit_timing_advantage"
                timing_only = True
            kinds.append(kind)
            rows.append({"opponent_scenario": name, "end_gap_ms": round(end_gap, 1), "outcome_kind": kind})
        post_pit = horizon - offset
        candidates.append({
            "pit_entry_lap": entry,
            "post_pit_laps_in_horizon": post_pit,
            "player_time_ms": round(player_ms, 1),
            "pit_timing_delta_ms": round(player_ms - baseline, 1),
            "rejoin_position": rejoin.get("predicted_rejoin_position"),
            "traffic_risk": rejoin.get("traffic_risk"),
            "traffic_delay_in_ranking": False,
            "scenarios": rows,
        })
    recommendation, outcome = _call_from_kinds(kinds, timing_only)
    return {"recommendation": recommendation, "outcome_kind": outcome, "candidates": candidates, "baseline_ms": round(baseline, 1)}


def evaluate_strategy(
    snapshot: Mapping[str, Any],
    *,
    pit_loss_s: Optional[float],
    pit_loss_evidence: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    completed = _int(snapshot.get("completed_lap"))
    total = _int(snapshot.get("total_laps"))
    player = snapshot.get("player") if isinstance(snapshot.get("player"), dict) else {}
    out: Dict[str, Any] = {
        "schema_version": SCHEMA,
        "mode": "shadow",
        "session_uid": snapshot.get("session_uid"),
        "completed_lap": completed,
        "horizon_laps": None,
        "horizon_label": None,
        "recommendation": None,
        "outcome_kind": None,
        "target": None,
        "candidates": [],
        "traffic_delay_in_ranking": False,
        "assumptions": [],
    }
    if completed is None or total is None:
        out["recommendation"] = "not_eligible"
        out["reasons"] = ["missing lap or race distance"]
        return out
    if total <= 5:
        out["recommendation"] = "not_eligible"
        out["reasons"] = ["five-lap race; a stop is not required and an undercut does not fit"]
        return out
    if completed + 1 >= total:
        out["recommendation"] = "not_eligible"
        out["reasons"] = ["no pit entry remains before the flag"]
        return out
    if snapshot.get("safety_car_status") not in (None, "none", 0):
        out["recommendation"] = "not_eligible"
        out["reasons"] = ["safety car or virtual safety car"]
        return out
    horizon, offsets, label = comparison_window(completed, total)
    if horizon is None:
        out["recommendation"] = "insufficient_evidence"
        out["reasons"] = ["not enough laps left for a stop and two laps on the new tyres"]
        return out
    pos = _int(player.get("position"))
    ahead = _car_at(snapshot, pos - 1) if pos and pos > 1 else None
    behind = _car_at(snapshot, pos + 1) if pos else None
    target = ahead or behind
    role = "car_ahead" if ahead is not None else "car_behind"
    if target is None or target.get("gap_source") not in USABLE or not target.get("gap_usable"):
        out["recommendation"] = "not_eligible"
        out["reasons"] = ["no measured gap to the car immediately ahead or behind"]
        return out
    forecast = snapshot.get("forecast") if isinstance(snapshot.get("forecast"), dict) else {}
    current = forecast.get("current_pace_ms") or player.get("last_lap_time_ms")
    fresh = forecast.get("fresh_pace_ms")
    if pit_loss_s is None or current is None or fresh is None or target.get("last_lap_time_ms") is None:
        out["recommendation"] = "insufficient_evidence"
        out["reasons"] = ["pace forecast, rival lap time, or pit loss is missing"]
        out["target"] = {"role": role, "vehicle_idx": target.get("vehicle_idx"), "position": target.get("position")}
        return out
    gap_ms = player.get("gap_to_car_in_front_ms") if ahead is not None else target.get("delta_to_car_in_front_ms")
    if gap_ms is None:
        out["recommendation"] = "insufficient_evidence"
        out["reasons"] = ["the gap to the target car is missing"]
        return out
    rival_last = float(target["last_lap_time_ms"])
    deg_ms = float(forecast.get("degradation_ms_per_lap") or 0.0)
    primary = _score(
        completed=completed, horizon=horizon, offsets=offsets, role=role, gap_ms=float(gap_ms),
        current_ms=float(current), fresh_ms=float(fresh), deg_ms=deg_ms, pit_ms=float(pit_loss_s) * 1000.0,
        rival_current_ms=rival_last, rival_fresh_ms=rival_last, snapshot=snapshot,
        pit_loss_s=float(pit_loss_s), pit_loss_evidence=pit_loss_evidence,
    )
    rival_fresh = _rival_fresh_ms(rival_last, _int(target.get("tyre_age_laps")), deg_ms)
    sensitivity = {"rival_pace_source": "last_lap_persists", "rival_fresh_ms": None, "flipped": False}
    recommendation = primary["recommendation"]
    outcome = primary["outcome_kind"]
    if rival_fresh is not None and abs(rival_fresh - rival_last) > 1:
        alt = _score(
            completed=completed, horizon=horizon, offsets=offsets, role=role, gap_ms=float(gap_ms),
            current_ms=float(current), fresh_ms=float(fresh), deg_ms=deg_ms, pit_ms=float(pit_loss_s) * 1000.0,
            rival_current_ms=rival_last, rival_fresh_ms=rival_fresh, snapshot=snapshot,
            pit_loss_s=float(pit_loss_s), pit_loss_evidence=pit_loss_evidence,
        )
        sensitivity = {
            "rival_pace_source": "age_reset_using_forecast_degradation_not_an_opponent_fit",
            "rival_fresh_ms": round(rival_fresh, 1),
            "alternate_recommendation": alt["recommendation"],
            "flipped": alt["recommendation"] != recommendation,
        }
        if sensitivity["flipped"] and recommendation in ("undercut_opportunity", "overcut_opportunity"):
            recommendation = "insufficient_evidence"
            outcome = "rival_fresh_pace_changes_the_call"
    band_calls = []
    for seconds in SENSITIVITY_S:
        band = _score(
            completed=completed, horizon=horizon, offsets=offsets, role=role, gap_ms=float(gap_ms),
            current_ms=float(current), fresh_ms=float(fresh), deg_ms=deg_ms, pit_ms=seconds * 1000.0,
            rival_current_ms=rival_last, rival_fresh_ms=rival_last, snapshot=snapshot,
            pit_loss_s=seconds, pit_loss_evidence=pit_loss_evidence,
        )
        band_calls.append({"pit_loss_s": seconds, "recommendation": band["recommendation"]})
    if recommendation in ("undercut_opportunity", "overcut_opportunity"):
        names = {row["recommendation"] for row in band_calls}
        if len(names) > 1:
            recommendation = "insufficient_evidence"
            outcome = "pit_loss_band_changes_the_call"
    out.update(
        horizon_laps=horizon,
        horizon_label=label,
        recommendation=recommendation,
        outcome_kind=outcome,
        target={
            "role": role,
            "vehicle_idx": target.get("vehicle_idx"),
            "position": target.get("position"),
            "gap_ms": int(gap_ms),
            "gap_source": target.get("gap_source"),
            "tyre_age_laps": target.get("tyre_age_laps"),
        },
        candidates=primary["candidates"],
        rival_pace=sensitivity,
        pit_loss_band=band_calls,
        assumptions=[
            "rival fresh pace is the last lap unless a labeled age-reset sensitivity is shown",
            "the forecast degradation used in that sensitivity is not an opponent fit",
            "traffic delay is not added to the ranked time",
            "one horizon is used for every candidate",
            "a later mandatory stop outside the horizon is not priced",
        ],
        reasons=[
            "opponent pit timing is a set of scenarios, not an observed plan",
            "a faster stop that leaves the rival ahead is not called an undercut",
        ],
    )
    return out
