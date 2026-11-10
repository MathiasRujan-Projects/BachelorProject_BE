"""Shadow early-pit timing against a two-lap delay.

A decision after completed lap L pits at the end of lap L+1. STAY_OUT in this
module means the matched stop is at the end of lap L+H (H = 2 by default), not
a permanent stay-out. Both branches pay the pit loss once.

``pit_timing_advantage_s`` is how much faster the earlier stop is over that
window. It is not a completed undercut. ``opponent_undercut_feasibility`` says
whether the same window also puts the player ahead of the car in front.
Nothing here changes live BOX/STAY_OUT or radio.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional

from telemetry.opponent_field import GAP_ESTIMATED, GAP_OBSERVED, GAP_SIMULATED
from telemetry.race_sim import traffic_loss_ms

USABLE = frozenset({GAP_OBSERVED, GAP_SIMULATED})


@dataclass(frozen=True)
class UndercutConfig:
    horizon_laps: int = 2
    deadband_s: float = 0.5
    traffic_slow_s: float = 1.0
    traffic_cap_s: float = 1.5


def _ahead(snapshot: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    player_pos = (snapshot.get("player") or {}).get("position")
    if not isinstance(player_pos, int) or player_pos <= 1:
        return None
    found = [c for c in snapshot.get("opponents") or [] if c.get("position") == player_pos - 1]
    if len(found) != 1:
        return None
    return found[0]


def _stop(status: str, recommendation: Optional[str], reasons: List[str], **extra: Any) -> Dict[str, Any]:
    return {
        "schema_version": "shadow_pit_timing_v1",
        "evaluator": "shadow_early_pit_timing",
        "status": status,
        "recommendation": recommendation,
        "reasons": reasons,
        "exploratory_threshold": True,
        "pit_timing_advantage_s": None,
        "predicted_rejoin_position": None,
        "opponent_undercut_feasibility": "not_evaluated",
        **extra,
    }


def evaluate(snapshot: Mapping[str, Any], config: Optional[UndercutConfig] = None) -> Dict[str, Any]:
    cfg = config or UndercutConfig()
    lap = snapshot.get("completed_lap")
    total = snapshot.get("total_laps")
    player = snapshot.get("player") or {}
    reasons: List[str] = []
    if not isinstance(lap, int) or not isinstance(total, int):
        return _stop("not_eligible", None, ["missing lap or race distance"])
    # Pit entry is the end of L+1, and the matched later stop is lap L+H.
    if lap < 2 or lap + cfg.horizon_laps >= total or lap + 1 >= total:
        return _stop("not_eligible", None, ["pit entry would be the last lap or the horizon does not fit"])
    if snapshot.get("safety_car_status") not in (None, "none", 0):
        return _stop("not_eligible", None, ["safety car or VSC"])
    forecast = snapshot.get("forecast") or {}
    if forecast.get("source") not in ("simulated_calibration", "phase5") or forecast.get("fresh_pace_ms") is None:
        return _stop("insufficient_evidence", "insufficient_evidence", ["no usable pace forecast"])
    if snapshot.get("pit_loss_s") is None:
        return _stop("insufficient_evidence", "insufficient_evidence", ["no pit-loss estimate"])
    ahead = _ahead(snapshot)
    if ahead is None:
        return _stop("not_eligible", None, ["no single car immediately ahead"])
    if ahead.get("in_pit"):
        return _stop("not_eligible", None, ["car ahead is in the pit lane"])
    if ahead.get("last_lap_time_ms") is None or ahead.get("compound_actual") is None or ahead.get("tyre_age_laps") is None:
        return _stop("insufficient_evidence", "insufficient_evidence", ["car ahead is missing pace, compound, or tyre age"])
    gap_source = player.get("gap_source")
    gap_ms = player.get("gap_to_car_in_front_ms")
    if gap_source == GAP_ESTIMATED or gap_source not in USABLE or gap_ms is None:
        return _stop("insufficient_evidence", "insufficient_evidence", [f"gap source {gap_source} is not a measured gap"])

    pit_loss_s = float(snapshot["pit_loss_s"])
    fresh_s = float(forecast["fresh_pace_ms"]) / 1000.0
    current_s = float(forecast.get("current_pace_ms") or player.get("last_lap_time_ms")) / 1000.0
    deg_s = float(forecast.get("degradation_ms_per_lap") or 0.0) / 1000.0
    opp_s = float(ahead["last_lap_time_ms"]) / 1000.0
    h = cfg.horizon_laps

    # H racing laps and one pit loss on each branch. BOX stops on the first of them.
    box_s = pit_loss_s + current_s
    for i in range(h - 1):
        box_s += fresh_s + deg_s * i
    stay_s = pit_loss_s
    for i in range(h):
        stay_s += current_s + deg_s * i

    opp_window = opp_s * h
    gap_s = float(gap_ms) / 1000.0
    end_gap_box = gap_s + box_s - opp_window
    end_gap_stay = gap_s + stay_s - opp_window
    matched_delta_s = box_s - stay_s  # negative: boxing is faster. Pit loss is in both.

    traffic_s = 0.0
    traffic_status = "known"
    pit_loss_ms = pit_loss_s * 1000.0
    # One car: the first one this stop would drop the player behind. Not every car in the window.
    rejoin_behind: Optional[tuple] = None
    for car in snapshot.get("opponents") or []:
        if car.get("vehicle_idx") == ahead.get("vehicle_idx"):
            continue
        if not car.get("position") or not player.get("position") or car["position"] <= player["position"]:
            continue
        if (
            not car.get("gap_usable")
            or car.get("gap_source") not in USABLE
            or car.get("delta_to_leader_ms") is None
            or ahead.get("delta_to_leader_ms") is None
            or car.get("last_lap_time_ms") is None
        ):
            traffic_status = "unknown"
            continue
        player_leader = float(ahead["delta_to_leader_ms"]) + gap_ms
        behind_ms = float(car["delta_to_leader_ms"]) - player_leader
        if behind_ms < 0 or behind_ms > pit_loss_ms:
            continue
        if rejoin_behind is None or behind_ms < rejoin_behind[0]:
            rejoin_behind = (behind_ms, car)
    if traffic_status == "known" and rejoin_behind is not None:
        # Same rule as the simulator: a loss only if the stop leaves the player
        # within the traffic gap of a slower car. A car 10 s back is not a train.
        behind_ms, car = rejoin_behind
        gap_after = pit_loss_ms - behind_ms
        traffic_s = traffic_loss_ms(fresh_s * 1000.0, gap_after, float(car["last_lap_time_ms"])) / 1000.0

    if traffic_status == "unknown":
        reasons.append("a car behind the player has no measured gap, so the rejoin car is unknown")

    end_gap_box += traffic_s
    matched_delta_s += traffic_s
    # Positive: the earlier stop is faster. Pit loss is in both windows, so it cancels.
    pit_timing_advantage_s = -matched_delta_s
    places_lost = 0
    if traffic_status == "known":
        for car in snapshot.get("opponents") or []:
            if car.get("vehicle_idx") == ahead.get("vehicle_idx"):
                continue
            if not car.get("position") or car["position"] <= player["position"]:
                continue
            behind_ms = float(car["delta_to_leader_ms"]) - (float(ahead["delta_to_leader_ms"]) + gap_ms)
            if 0 < behind_ms <= pit_loss_ms:
                places_lost += 1
        predicted_rejoin = int(player["position"]) + places_lost
    else:
        predicted_rejoin = None
        reasons.append("a car behind the player has no measured gap, so the rejoin car is unknown")

    if end_gap_box < 0:
        feasibility = "feasible_in_horizon"
        pass_reason = "the window puts the player ahead of the car in front; this is still not a measured pass"
    else:
        feasibility = "not_feasible_in_horizon"
        pass_reason = (
            "the horizon does not repay pit loss plus the gap; "
            "box_shadow would be an earlier pit, not a completed undercut"
        )

    recommendation = "insufficient_evidence"
    status = "insufficient_evidence"
    if traffic_status == "known":
        status = "ok"
        if pit_timing_advantage_s > cfg.deadband_s:
            recommendation = "box_shadow"
        elif pit_timing_advantage_s < -cfg.deadband_s:
            recommendation = "stay_out_shadow"
        else:
            recommendation = "near_tie"
            reasons.append("valid estimate inside the exploratory dead band")
    else:
        reasons.append("traffic unknown, so no timing call")

    return {
        "schema_version": "shadow_pit_timing_v1",
        "evaluator": "shadow_early_pit_timing",
        "status": status,
        "recommendation": recommendation,
        "reasons": reasons,
        "exploratory_threshold": True,
        "deadband_s": cfg.deadband_s,
        "horizon_laps": h,
        "pit_entry_lap": lap + 1,
        "matched_stop_lap_if_stay": lap + h,
        "ahead_vehicle_idx": ahead.get("vehicle_idx"),
        "gap_source": gap_source,
        "gap_s": round(gap_s, 3),
        "box_window_s": round(box_s, 3),
        "stay_window_s": round(stay_s, 3),
        "pit_timing_advantage_s": round(pit_timing_advantage_s, 3),
        "matched_delta_s": round(matched_delta_s, 3),
        "end_gap_box_s": round(end_gap_box, 3),
        "end_gap_stay_s": round(end_gap_stay, 3),
        "traffic_penalty_s": round(traffic_s, 3),
        "traffic_status": traffic_status,
        "predicted_rejoin_position": predicted_rejoin,
        "opponent_undercut_feasibility": feasibility,
        "passes_car_ahead": end_gap_box < 0,
        "pass_reason": pass_reason,
        "pit_loss_counted_once_per_branch": True,
        "terminal_state": "both branches include exactly one pit; opponent pit plan is not used",
        "comparison": "equivalent H-lap window and one pit each; residual stop after the window is not charged again",
    }
