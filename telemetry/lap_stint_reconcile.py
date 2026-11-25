"""Reconcile in-lap tyre stops when lap-start compound lags the pit (Spa-style line)."""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping, Optional, Sequence

from telemetry.feature_validator import WEAR_RESET_THRESHOLD
from telemetry.race_state import LapSnapshot

_STOP_WEAR_DELTA = WEAR_RESET_THRESHOLD


def _int(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _live_tyre(telemetry: Optional[Mapping[str, Any]]) -> tuple[Optional[int], Optional[int]]:
    if not isinstance(telemetry, dict):
        return None, None
    tyres = telemetry.get("tyre_data")
    if not isinstance(tyres, dict):
        return None, None
    compound = _int(tyres.get("tyre_compound_actual") or tyres.get("compound_actual") or tyres.get("compound"))
    age = _int(tyres.get("tyre_age_laps") or tyres.get("tyre_age"))
    return compound, age


def _pit_counter_increased(telemetry: Optional[Mapping[str, Any]], previous: Optional[LapSnapshot]) -> bool:
    if previous is None or not isinstance(telemetry, dict):
        return False
    rs = telemetry.get("race_state")
    if not isinstance(rs, dict):
        return False
    try:
        now = int(rs.get("num_pit_stops") or 0)
        pit_status = int(rs.get("pit_status") or 0)
    except (TypeError, ValueError):
        return False
    if pit_status > 0:
        return True
    return now > 0 and (previous.tyre_age_at_start or 0) > 1


def lap_tyres_effective(
    current: LapSnapshot,
    previous: Optional[LapSnapshot],
    *,
    telemetry: Optional[Mapping[str, Any]] = None,
    next_lap: Optional[LapSnapshot] = None,
) -> LapSnapshot:
    """Apply pit evidence to the completed lap before strategy and radio run."""
    wear_reset = current.wear_delta_avg is not None and float(current.wear_delta_avg) < _STOP_WEAR_DELTA
    live_compound, live_age = _live_tyre(telemetry)
    compound_change = (
        previous is not None
        and previous.compound_at_start is not None
        and live_compound is not None
        and int(previous.compound_at_start) != int(live_compound)
    )
    age_reset = (
        previous is not None
        and previous.tyre_age_at_start is not None
        and live_age is not None
        and int(live_age) < int(previous.tyre_age_at_start)
    )
    inlap_evidence = current.pit_this_lap or current.is_inlap or wear_reset
    next_stop = (
        next_lap is not None
        and previous is not None
        and inlap_evidence
        and (
            (
                next_lap.compound_at_start is not None
                and previous.compound_at_start is not None
                and int(next_lap.compound_at_start) != int(previous.compound_at_start)
            )
            or (
                next_lap.tyre_age_at_start is not None
                and previous.tyre_age_at_start is not None
                and int(next_lap.tyre_age_at_start) < int(previous.tyre_age_at_start)
            )
        )
    )
    stop = bool(
        inlap_evidence
        or compound_change
        or age_reset
        or _pit_counter_increased(telemetry, previous)
        or next_stop
    )
    if not stop:
        return current

    compound = current.compound_at_start
    age = current.tyre_age_at_start
    if live_compound is not None:
        compound = live_compound
    elif next_lap is not None and next_lap.compound_at_start is not None:
        compound = next_lap.compound_at_start
    if live_age is not None:
        age = live_age
    elif next_lap is not None and next_lap.tyre_age_at_start is not None:
        age = next_lap.tyre_age_at_start

    return replace(
        current,
        pit_this_lap=True,
        is_inlap=current.is_inlap or wear_reset or compound_change or age_reset or next_stop,
        compound_at_start=compound,
        tyre_age_at_start=age,
    )


def reassign_stints(laps: list[LapSnapshot]) -> list[LapSnapshot]:
    """Rebuild stint_id / lap_in_stint after in-lap compound fixes."""
    from telemetry.feature_builder import is_new_stint

    prev: Optional[LapSnapshot] = None
    stint_id = 0
    lap_in = 0
    out: list[LapSnapshot] = []
    for lap in laps:
        pit_stops = 1 if lap.pit_this_lap else 0
        prev_pit = 1 if prev and prev.pit_this_lap else 0
        new = is_new_stint(
            lap_number=lap.lap_number,
            tyre_age=lap.tyre_age_at_start,
            prev_tyre_age=None if prev is None else prev.tyre_age_at_start,
            pit_stops=pit_stops,
            prev_pit_stops=prev_pit,
            compound=lap.compound_at_start,
            prev_compound=None if prev is None else prev.compound_at_start,
            has_previous=prev is not None,
        )
        if wear_stint_boundary(lap, prev):
            new = True
        if new:
            stint_id += 1
            lap_in = 1
        else:
            lap_in += 1
        out.append(replace(lap, stint_id=stint_id, lap_in_stint=lap_in))
        prev = out[-1]
    return out


def wear_stint_boundary(current: LapSnapshot, previous: Optional[LapSnapshot]) -> bool:
    if previous is None:
        return False
    if current.wear_delta_avg is not None and float(current.wear_delta_avg) < _STOP_WEAR_DELTA:
        return True
    if (
        previous.compound_at_start is not None
        and current.compound_at_start is not None
        and int(previous.compound_at_start) != int(current.compound_at_start)
        and current.pit_this_lap
    ):
        return True
    if (
        previous.tyre_age_at_start is not None
        and current.tyre_age_at_start is not None
        and int(current.tyre_age_at_start) < int(previous.tyre_age_at_start)
        and current.pit_this_lap
    ):
        return True
    return False


def reconcile_snapshots(
    snaps: Sequence[LapSnapshot],
    *,
    telemetry: Optional[Mapping[str, Any]] = None,
) -> list[LapSnapshot]:
    """Ordered snapshots with in-lap stop evidence applied."""
    ordered = sorted(snaps, key=lambda s: (s.session_uid, s.vehicle_idx, s.lap_number))
    out: list[LapSnapshot] = []
    by_car: dict[tuple[int, int], list[LapSnapshot]] = {}
    for snap in ordered:
        by_car.setdefault((snap.session_uid, snap.vehicle_idx), []).append(snap)

    for _key, laps in by_car.items():
        patched: list[LapSnapshot] = []
        max_lap = max(l.lap_number for l in laps)
        for i, lap in enumerate(laps):
            prev = laps[i - 1] if i > 0 else None
            nxt = laps[i + 1] if i + 1 < len(laps) else None
            tel = telemetry if lap.lap_number == max_lap else None
            patched.append(lap_tyres_effective(lap, prev, telemetry=tel, next_lap=nxt))
        out.extend(reassign_stints(patched))
    return sorted(out, key=lambda s: (s.session_uid, s.vehicle_idx, s.lap_number))


def tyre_stop_completed(
    previous: Optional[LapSnapshot],
    current: LapSnapshot,
    *,
    telemetry: Optional[Mapping[str, Any]] = None,
    next_lap: Optional[LapSnapshot] = None,
) -> bool:
    """Whether a tyre change is confirmed on this completed lap."""
    from telemetry.strategy_sim import is_real_tyre_stop

    effective = lap_tyres_effective(current, previous, telemetry=telemetry, next_lap=next_lap)
    if previous is None:
        return False
    if is_real_tyre_stop(previous, effective):
        return True
    return bool(
        effective.pit_this_lap
        and (
            wear_stint_boundary(effective, previous)
            or (effective.compound_at_start is not None and previous.compound_at_start is not None)
        )
    )