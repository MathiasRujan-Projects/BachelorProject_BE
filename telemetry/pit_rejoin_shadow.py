"""Shadow pit-rejoin estimate. Does not choose BOX or speak on the radio.

A decision after completed lap L enters the pits at the end of lap L+1.
Cars behind whose measured gap is smaller than the pit loss reach the
rejoin slot while the player is in the lane. The field is not frozen.

``estimated_from_distance`` gaps are reported and are not used as measured
time. The game's pit-rejoin position is stored beside the estimate and is
not treated as the result.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

SCHEMA = "pit_rejoin_shadow_v1"
USABLE = frozenset({"observed_udp", "simulated_observed"})
CLEAN_AIR_MS = 2000
CLOSE_MS = 1000
GROUP_MS = 1500
SLOW_AHEAD_MS = 300
# Plausible band around the Phase 6 pooled fallback. Not a Mexico measurement.
SENSITIVITY_S = (16.0, 20.855, 26.0)


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _cars(snapshot: Mapping[str, Any]) -> List[Dict[str, Any]]:
    return [c for c in snapshot.get("opponents") or [] if isinstance(c, dict)]


def _usable(car: Mapping[str, Any]) -> bool:
    return bool(
        car.get("gap_usable")
        and car.get("gap_source") in USABLE
        and not car.get("stale")
        and car.get("strategy_gap_to_leader_ms") is not None
        and not car.get("in_pit")
    )


def _player_gap_to_leader(snapshot: Mapping[str, Any]) -> tuple[Optional[int], str]:
    player = snapshot.get("player") if isinstance(snapshot.get("player"), dict) else {}
    pos = _int(player.get("position"))
    if pos == 1:
        return 0, "player is leading"
    if player.get("gap_source") not in USABLE or player.get("gap_to_car_in_front_ms") is None:
        return None, "player gap to the car ahead is not a measured gap"
    ahead = [c for c in _cars(snapshot) if _int(c.get("position")) == pos - 1]
    if len(ahead) != 1 or not _usable(ahead[0]):
        return None, "the car ahead has no fresh measured gap to the leader"
    gap = int(ahead[0]["strategy_gap_to_leader_ms"]) + int(player["gap_to_car_in_front_ms"])
    return gap, "car ahead gap to leader plus player gap to that car"


def _same_lap(car: Mapping[str, Any], player_lap: Optional[int]) -> Optional[bool]:
    lap = _int(car.get("current_lap_num"))
    if player_lap is None or lap is None:
        return None
    return lap == player_lap


def _projected_gap(raw_gap: int, pace_ms: Optional[int], reference_pace_ms: Optional[int], laps: int) -> tuple[int, bool]:
    """Move a time-gap by relative pace over ``laps`` on-track laps. Pace is optional."""
    if pace_ms is None or reference_pace_ms is None or laps <= 0:
        return raw_gap, False
    return raw_gap + (pace_ms - reference_pace_ms) * laps, True


def _field_at_exit(
    snapshot: Mapping[str, Any],
    pit_loss_ms: int,
    *,
    laps_together: int,
) -> Optional[Dict[str, Any]]:
    """Place at pit exit. Cars gain or lose ground on the in-lap, then the stop adds pit loss."""
    player = snapshot.get("player") if isinstance(snapshot.get("player"), dict) else {}
    pos = _int(player.get("position"))
    player_gap, why = _player_gap_to_leader(snapshot)
    if pos is None or player_gap is None:
        return None
    player_pace = _int(player.get("last_lap_time_ms"))
    player_lap = _int(snapshot.get("telemetry_current_lap"))
    player_exit, player_moved = _projected_gap(player_gap, player_pace, player_pace, laps_together)
    player_exit += pit_loss_ms
    seen = set()
    ahead = []
    behind_exit = []
    different = []
    pace_used = player_moved
    for car in _cars(snapshot):
        idx = car.get("vehicle_idx")
        if idx in seen:
            continue
        seen.add(idx)
        if not _usable(car):
            continue
        same = _same_lap(car, player_lap)
        if same is False:
            different.append(idx)
            continue
        raw = int(car["strategy_gap_to_leader_ms"])
        projected, moved = _projected_gap(raw, _int(car.get("last_lap_time_ms")), player_pace, laps_together)
        pace_used = pace_used or moved
        row = dict(car)
        row["projected_gap_to_leader_ms"] = projected
        if projected < player_exit:
            ahead.append(row)
        else:
            behind_exit.append(row)
    passed = [c for c in ahead if _int(c.get("position")) is not None and int(c["position"]) > pos]
    dropped = [c for c in behind_exit if _int(c.get("position")) is not None and int(c["position"]) < pos]
    return {
        "why": why,
        "player_exit_gap": player_exit,
        "rejoin_position": pos + len(passed) - len(dropped),
        "ahead": ahead,
        "behind": behind_exit,
        "different": different,
        "pace_applied": pace_used and laps_together > 0 and player_pace is not None,
        "classification_position": pos,
    }


def _traffic(
    ahead: Optional[Mapping[str, Any]],
    ahead_gap_ms: Optional[int],
    behind_gap_ms: Optional[int],
    player_lap_ms: Optional[int],
    group: int,
    *,
    different_lap: bool,
) -> Dict[str, Any]:
    delay = None
    reason = "no measured slower car inside the rejoin window"
    if ahead is None or ahead_gap_ms is None:
        kind = "clean_air"
    elif different_lap:
        kind = "different_lap"
        reason = "nearest car ahead is on a different lap"
    elif ahead.get("in_pit"):
        kind = "rival_in_pit"
        reason = "nearest car ahead is already in the pit lane"
    elif ahead_gap_ms <= CLOSE_MS and behind_gap_ms is not None and behind_gap_ms <= CLOSE_MS:
        kind = "close_group"
        reason = "cars on both sides are inside one second"
    elif group >= 2:
        kind = "pit_train"
        reason = "two or more cars sit inside 1.5 s ahead of the rejoin slot"
    else:
        ahead_lap = _int(ahead.get("last_lap_time_ms"))
        if (
            ahead_gap_ms <= GROUP_MS
            and ahead_lap is not None
            and player_lap_ms is not None
            and ahead_lap >= player_lap_ms + SLOW_AHEAD_MS
        ):
            kind = "slower_traffic"
            delay = min(1500, ahead_lap - player_lap_ms)
            reason = "heuristic one-lap cap, not a calibrated traffic penalty"
        elif ahead_gap_ms >= CLEAN_AIR_MS:
            kind = "clean_air"
            reason = "gap to the car ahead of the rejoin slot is at least 2 s"
        else:
            kind = "close_traffic"
            reason = "a car is close ahead and relative pace does not support a time loss"
    return {
        "traffic_risk": kind,
        "bounded_delay_ms": delay,
        "delay_meaning": reason,
        "delay_role": "heuristic_not_calibrated" if delay is not None else None,
        "delay_in_strategy_ranking": False,
    }


def predict_rejoin(
    snapshot: Mapping[str, Any],
    *,
    pit_entry_lap: int,
    pit_loss_s: Optional[float],
    pit_loss_evidence: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Rejoin estimate for a pit entry at the end of ``pit_entry_lap``."""
    completed = _int(snapshot.get("completed_lap"))
    total = _int(snapshot.get("total_laps"))
    player = snapshot.get("player") if isinstance(snapshot.get("player"), dict) else {}
    evidence = dict(pit_loss_evidence or {})
    base: Dict[str, Any] = {
        "schema_version": SCHEMA,
        "mode": "shadow",
        "session_uid": snapshot.get("session_uid"),
        "completed_lap": completed,
        "pit_entry_lap": pit_entry_lap,
        "pit_loss_s": pit_loss_s,
        "pit_loss_source": evidence.get("source"),
        "pit_loss_reliability": evidence.get("reliability"),
        "pit_loss_n_stops": evidence.get("n_stops"),
        "game_rejoin_position": (snapshot.get("reference") or {}).get("pit_rejoin_position_game")
        if isinstance(snapshot.get("reference"), dict)
        else None,
        "game_rejoin_role": "separate_reference_not_truth",
        "predicted_rejoin_position": None,
        "car_ahead": None,
        "car_behind": None,
        "traffic_risk": None,
        "bounded_delay_ms": None,
        "evidence_quality": "unavailable",
        "missing": [],
        "assumptions": [],
    }
    if completed is None or total is None:
        base["status"] = "not_eligible"
        base["missing"] = ["lap or race distance"]
        return base
    if pit_entry_lap >= total or pit_entry_lap <= completed:
        base["status"] = "not_eligible"
        base["missing"] = ["pit entry is not a racing lap before the flag"]
        return base
    if pit_loss_s is None:
        base["status"] = "insufficient_evidence"
        base["missing"] = ["pit loss"]
        return base
    player_gap, gap_why = _player_gap_to_leader(snapshot)
    if player_gap is None:
        base["status"] = "insufficient_evidence"
        base["missing"] = [gap_why]
        return base
    pit_ms = int(round(float(pit_loss_s) * 1000.0))
    laps_together = pit_entry_lap - completed
    field = _field_at_exit(snapshot, pit_ms, laps_together=laps_together)
    if field is None:
        base["status"] = "insufficient_evidence"
        base["missing"] = ["player position or gap"]
        return base
    player_lap = _int(snapshot.get("telemetry_current_lap"))
    exit_gap = field["player_exit_gap"]
    ahead = field["ahead"]
    behind = field["behind"]
    different = field["different"]
    usable = ahead + behind
    car_ahead = max(ahead, key=lambda c: int(c["projected_gap_to_leader_ms"]), default=None)
    car_behind = min(behind, key=lambda c: int(c["projected_gap_to_leader_ms"]), default=None)
    ahead_gap = None if car_ahead is None else exit_gap - int(car_ahead["projected_gap_to_leader_ms"])
    behind_gap = None if car_behind is None else int(car_behind["projected_gap_to_leader_ms"]) - exit_gap
    group = sum(1 for c in ahead if 0 <= exit_gap - int(c["projected_gap_to_leader_ms"]) <= GROUP_MS)
    different_ahead = bool(car_ahead is not None and _same_lap(car_ahead, player_lap) is False)
    traffic = _traffic(
        car_ahead,
        ahead_gap,
        behind_gap,
        _int(player.get("last_lap_time_ms")),
        group,
        different_lap=different_ahead,
    )
    sensitivity = []
    for seconds in SENSITIVITY_S:
        alt = _field_at_exit(snapshot, int(round(seconds * 1000)), laps_together=laps_together)
        sensitivity.append({
            "pit_loss_s": seconds,
            "rejoin_position": None if alt is None else alt["rejoin_position"],
        })
    positions = [row["rejoin_position"] for row in sensitivity if row["rejoin_position"] is not None]
    assumptions = [
        "in-lap relative pace moves each measured gap, then the stop adds the pit loss",
        "this is the place at pit exit, not the place after the following lap",
        field["why"],
    ]
    if not field["pace_applied"]:
        assumptions.append("lap times missing; gaps stay at the decision until the stop")
    if pit_entry_lap > completed + 1:
        assumptions.append("laps before this later entry use the decision-time lap times, not a resimulation")
    if different:
        assumptions.append("cars on another lap are listed and are not counted as rivals")
    if player_lap is None or any(c.get("current_lap_num") is None for c in usable):
        assumptions.append("lap count missing on at least one car; usable gaps are treated as race order")
    quality = "measured_gaps"
    if evidence.get("reliability") in (None, "fallback") or evidence.get("n_stops") in (0, None):
        quality = "measured_gaps_fallback_pit_loss"
    base.update(
        status="ok",
        classification_position=field["classification_position"],
        pit_exit_position=field["rejoin_position"],
        predicted_rejoin_position=field["rejoin_position"],
        pace_applied=field["pace_applied"],
        car_ahead=None if car_ahead is None else {
            "vehicle_idx": car_ahead.get("vehicle_idx"),
            "position": car_ahead.get("position"),
            "gap_ms": ahead_gap,
            "gap_source": car_ahead.get("gap_source"),
        },
        car_behind=None if car_behind is None else {
            "vehicle_idx": car_behind.get("vehicle_idx"),
            "position": car_behind.get("position"),
            "gap_ms": behind_gap,
            "gap_source": car_behind.get("gap_source"),
        },
        traffic_risk=traffic["traffic_risk"],
        bounded_delay_ms=traffic["bounded_delay_ms"],
        delay_meaning=traffic["delay_meaning"],
        different_lap_opponents=different,
        sensitivity=sensitivity,
        rejoin_position_range=None if not positions else [min(positions), max(positions)],
        evidence_quality=quality,
        assumptions=assumptions,
        counts={
            "opponents": len(_cars(snapshot)),
            "usable_measured": len(usable),
            "estimated_not_used": sum(1 for c in _cars(snapshot) if c.get("gap_source") == "estimated_from_distance"),
            "unavailable": sum(1 for c in _cars(snapshot) if c.get("gap_source") in (None, "unavailable")),
        },
    )
    return base
