"""Live, read-only opponent field snapshot with explicit evidence labels.

Phase 8.0 foundation: normalize what the UDP decoder already puts in live
telemetry. This module does not write the database, does not call the
Decision Engine, and must not be imported by player-only ML training.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

# Lap / status packets at 2–20 Hz. Older than this is labelled stale, not scored.
STALE_SECONDS = 5.0

# ParticipantData.m_yourTelemetry: 0 restricted, 1 public.
TELEMETRY_RESTRICTED = 0
TELEMETRY_PUBLIC = 1

# LapData.m_resultStatus
RESULT_INVALID = 0
RESULT_INACTIVE = 1
RESULT_ACTIVE = 2
RESULT_FINISHED = 3

PIT_NONE = 0
PIT_PITTING = 1
PIT_IN_AREA = 2

# F1 26 actual compounds. 0 is unset, not C0 (C0 is 21).
KNOWN_COMPOUNDS = frozenset({7, 8, 16, 17, 18, 19, 20, 21, 22})

EVIDENCE_OBSERVED = "observed"
EVIDENCE_RECONSTRUCTED = "reconstructed"
EVIDENCE_RESTRICTED = "restricted"
EVIDENCE_MISSING = "missing"
EVIDENCE_INVALID = "invalid"
EVIDENCE_STALE = "stale"
EVIDENCE_UNAVAILABLE = "unavailable"
EVIDENCE_SIMULATED = "simulated"

# Gap / position provenance. Estimates must not be passed to an undercut as a measured gap.
# simulated_observed is a race-sim value, never a claim that a UDP packet was captured.
GAP_OBSERVED = "observed_udp"
GAP_SIMULATED = "simulated_observed"
GAP_ESTIMATED = "estimated_from_distance"
GAP_UNAVAILABLE = "unavailable"
_USABLE_GAPS = frozenset({GAP_OBSERVED, GAP_SIMULATED})
_SOURCE_ALIAS = {
    "observed_udp": GAP_OBSERVED,
    "udp": GAP_OBSERVED,
    "simulated_observed": GAP_SIMULATED,
    "estimated_from_distance": GAP_ESTIMATED,
    "distance_rank": GAP_ESTIMATED,
    "unavailable": GAP_UNAVAILABLE,
    "unset": GAP_UNAVAILABLE,
}


def _num(value: Any) -> Optional[float]:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    if x != x:  # NaN
        return None
    return x


def _int(value: Any) -> Optional[int]:
    n = _num(value)
    return int(n) if n is not None else None


def _evidence(category: str, reason: str, source: str, session_time: Any = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {"category": category, "reason": reason, "source": source}
    t = _num(session_time)
    if t is not None:
        out["session_time"] = t
    return out


def _stale(source_time: Any, now: Any, source: str, field: str) -> Optional[Dict[str, Any]]:
    src = _num(source_time)
    current = _num(now)
    if src is None or current is None:
        return None
    age = current - src
    if age > STALE_SECONDS:
        return _evidence(
            EVIDENCE_STALE,
            f"{field} last updated {age:.1f}s before snapshot time",
            source,
            src,
        )
    return None


def _participant_map(rows: Any) -> Dict[int, Dict[str, Any]]:
    out: Dict[int, Dict[str, Any]] = {}
    for row in rows or []:
        if not isinstance(row, Mapping):
            continue
        idx = _int(row.get("vehicle_idx", row.get("index")))
        if idx is None:
            continue
        out[idx] = dict(row)
    return out


def _by_index(rows: Any, key: str = "index") -> Dict[int, Dict[str, Any]]:
    out: Dict[int, Dict[str, Any]] = {}
    for row in rows or []:
        if not isinstance(row, Mapping):
            continue
        idx = _int(row.get(key))
        if idx is None:
            continue
        out[idx] = dict(row)
    return out


def _source_name(value: Any) -> str:
    return _SOURCE_ALIAS.get(str(value or ""), GAP_UNAVAILABLE)


def _telemetry_setting(part: Optional[Mapping[str, Any]]) -> Optional[int]:
    if not part:
        return None
    v = _int(part.get("your_telemetry"))
    return v


def _compound_evidence(actual: Optional[int], active: bool, source_time: Any) -> Dict[str, Any]:
    if actual is None:
        return _evidence(EVIDENCE_MISSING, "compound not in live status", "car_status", source_time)
    if actual == 0:
        if active:
            return _evidence(
                EVIDENCE_INVALID,
                "actual compound 0 on an active car is unset, not C0",
                "car_status",
                source_time,
            )
        return _evidence(EVIDENCE_UNAVAILABLE, "empty slot or inactive car", "car_status", source_time)
    if actual not in KNOWN_COMPOUNDS:
        return _evidence(
            EVIDENCE_INVALID,
            f"actual compound {actual} is outside the F1 26 set",
            "car_status",
            source_time,
        )
    return _evidence(EVIDENCE_OBSERVED, "car status actual compound", "car_status", source_time)


def _restricted_or_observed(
    part: Optional[Mapping[str, Any]],
    *,
    present: bool,
    source: str,
    source_time: Any,
    field: str,
    restricted_zeros: bool,
) -> Dict[str, Any]:
    setting = _telemetry_setting(part)
    if setting == TELEMETRY_RESTRICTED:
        return _evidence(
            EVIDENCE_RESTRICTED,
            f"{field} is on the restricted-telemetry list; a 0 is not a measurement",
            source,
            source_time,
        )
    if not present:
        return _evidence(EVIDENCE_MISSING, f"{field} not in live state", source, source_time)
    if setting is None and restricted_zeros:
        return _evidence(
            EVIDENCE_UNAVAILABLE,
            f"{field} present but participant telemetry setting unknown; not treated as zero",
            source,
            source_time,
        )
    return _evidence(EVIDENCE_OBSERVED, f"{field} from {source}", source, source_time)


def snapshot_from_telemetry(telemetry: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Normalize the live grid. Missing values stay missing; 0 is never inferred."""
    tel = telemetry or {}
    now = tel.get("session_time")
    player = _int(tel.get("player_car_index"))
    uid = tel.get("session_uid")
    session = tel.get("session") if isinstance(tel.get("session"), Mapping) else {}
    participants = _participant_map(tel.get("participants"))
    progress = _by_index(tel.get("cars_progress"))
    compounds = _by_index(tel.get("cars_compounds"))
    inputs = _by_index(tel.get("cars_telemetry"))
    damage = _by_index(tel.get("cars_damage"))
    telemetry_2 = _by_index(tel.get("cars_telemetry_2"))
    history = tel.get("session_history_by_car") if isinstance(tel.get("session_history_by_car"), Mapping) else {}

    progress_t = tel.get("cars_progress_session_time")
    compounds_t = tel.get("cars_compounds_session_time")
    inputs_t = tel.get("cars_telemetry_session_time")
    damage_t = tel.get("cars_damage_session_time")

    provenance = str(tel.get("provenance") or "live")
    sc = _int(session.get("safety_car_status")) if session else None
    sc_name = {0: "none", 1: "safety_car", 2: "vsc", 3: "formation"}.get(sc) if sc is not None else None

    history_ids = {int(k) for k in history if isinstance(k, int) or (isinstance(k, str) and k.isdigit())}
    indexes = set(history_ids)
    for idx, row in progress.items():
        status = _int(row.get("result_status"))
        # 0 invalid and 1 inactive are empty slots. Do not promote them via telemetry arrays.
        if status is None or status >= RESULT_ACTIVE:
            indexes.add(idx)

    cars: List[Dict[str, Any]] = []
    for idx in sorted(indexes):
        if player is not None and idx == player:
            continue
        row = progress.get(idx) or {}
        tyres = compounds.get(idx) or {}
        part = participants.get(idx)
        inp = inputs.get(idx)
        dmg = damage.get(idx)
        t2 = telemetry_2.get(idx)
        result = _int(row.get("result_status"))
        active = result in (RESULT_ACTIVE, RESULT_FINISHED)
        pit = _int(row.get("pit_status"))
        actual = _int(tyres.get("tyre_compound_actual"))
        visual = _int(tyres.get("tyre_compound_visual"))
        age = _int(tyres.get("tyres_age_laps"))
        pos_src = _source_name(row.get("position_source"))
        delta_src = _source_name(row.get("delta_source"))

        evidence: Dict[str, Any] = {}
        stale_progress = _stale(progress_t, now, "lap_data", "cars_progress")
        if stale_progress:
            evidence["progress"] = stale_progress
        elif row and provenance == "synthetic":
            evidence["progress"] = _evidence(
                EVIDENCE_SIMULATED, "synthetic lap state, not a captured UDP packet", "race_sim", progress_t
            )
        elif row:
            evidence["progress"] = _evidence(EVIDENCE_OBSERVED, "lap data row", "lap_data", progress_t)
        else:
            evidence["progress"] = _evidence(EVIDENCE_MISSING, "no lap data row", "lap_data", now)

        if pos_src == GAP_ESTIMATED:
            evidence["position"] = _evidence(
                EVIDENCE_RECONSTRUCTED,
                "UDP position was 0; ranked by total_distance_m",
                "lap_data",
                progress_t,
            )
        elif pos_src == GAP_SIMULATED and _int(row.get("position")):
            evidence["position"] = _evidence(
                EVIDENCE_SIMULATED, "synthetic rank by cumulative time, not m_carPosition", "race_sim", progress_t
            )
        elif pos_src == GAP_OBSERVED and _int(row.get("position")):
            evidence["position"] = _evidence(EVIDENCE_OBSERVED, "m_carPosition", "lap_data", progress_t)
        elif active:
            evidence["position"] = _evidence(EVIDENCE_INVALID, "active car with unset position", "lap_data", progress_t)
        else:
            evidence["position"] = _evidence(EVIDENCE_UNAVAILABLE, "no race position", "lap_data", progress_t)

        if delta_src == GAP_ESTIMATED:
            evidence["gap"] = _evidence(
                EVIDENCE_RECONSTRUCTED,
                "UDP deltas were 0; converted from distance at 83.3 m/s. Not a measured gap.",
                "lap_data",
                progress_t,
            )
        elif delta_src == GAP_SIMULATED and row:
            evidence["gap"] = _evidence(
                EVIDENCE_SIMULATED,
                "synthetic elapsed-time gap, not a UDP delta",
                "race_sim",
                progress_t,
            )
        elif delta_src == GAP_OBSERVED and row:
            evidence["gap"] = _evidence(EVIDENCE_OBSERVED, "m_deltaToRaceLeader / car in front", "lap_data", progress_t)
        else:
            evidence["gap"] = _evidence(EVIDENCE_UNAVAILABLE, "no measured gap", "lap_data", progress_t)

        evidence["compound"] = _compound_evidence(actual, active, compounds_t)
        stale_compound = _stale(compounds_t, now, "car_status", "compound")
        if stale_compound and evidence["compound"]["category"] == EVIDENCE_OBSERVED:
            evidence["compound"] = stale_compound

        # Tyre age 0 is a valid fresh set. Only missing when the status row is absent.
        if not tyres:
            evidence["tyre_age"] = _evidence(EVIDENCE_MISSING, "no car status row", "car_status", compounds_t)
        elif provenance == "synthetic":
            evidence["tyre_age"] = _evidence(EVIDENCE_SIMULATED, "synthetic tyre age, not m_tyresAgeLaps", "race_sim", compounds_t)
        else:
            evidence["tyre_age"] = _evidence(EVIDENCE_OBSERVED, "m_tyresAgeLaps", "car_status", compounds_t)

        fuel = _num(tyres.get("fuel_in_tank")) if tyres else None
        evidence["fuel"] = _restricted_or_observed(
            part,
            present=fuel is not None,
            source="car_status",
            source_time=compounds_t,
            field="fuel",
            restricted_zeros=True,
        )
        if provenance == "synthetic" and evidence["fuel"]["category"] == EVIDENCE_OBSERVED:
            evidence["fuel"] = _evidence(EVIDENCE_SIMULATED, "synthetic fuel load, not a UDP sample", "race_sim", compounds_t)
        wear = dmg.get("tyre_wear") if dmg else None
        wear_present = isinstance(wear, list) and len(wear) == 4
        evidence["tyre_wear"] = _restricted_or_observed(
            part,
            present=wear_present,
            source="car_damage",
            source_time=damage_t,
            field="tyre wear",
            restricted_zeros=True,
        )
        if evidence["tyre_wear"]["category"] != EVIDENCE_OBSERVED:
            wear = None
            wear_present = False

        speed = _int(inp.get("speed")) if inp else None
        if inp:
            evidence["inputs"] = _evidence(
                EVIDENCE_OBSERVED,
                "packet 6 fields are not on the restricted list; online availability is still unconfirmed",
                "car_telemetry",
                inputs_t,
            )
        else:
            evidence["inputs"] = _evidence(EVIDENCE_MISSING, "no car telemetry row", "car_telemetry", now)

        hist = history.get(idx, history.get(str(idx)))
        if isinstance(hist, Mapping):
            evidence["session_history"] = _evidence(
                EVIDENCE_OBSERVED, "latest cycling session-history packet for this car", "session_history", now
            )
        else:
            evidence["session_history"] = _evidence(
                EVIDENCE_MISSING, "no session-history packet received for this car yet", "session_history", now
            )

        raw_leader = _int(row.get("delta_to_leader_ms"))
        raw_front = _int(row.get("delta_to_car_in_front_ms"))
        # A raw number without a source stays unavailable. An observed UDP gap is
        # strategy-eligible only while the lap-data sample has a session clock and
        # is inside the freshness window. Estimates stay labelled and unused.
        progress_fresh = (
            evidence["progress"]["category"] == EVIDENCE_OBSERVED
            and _num(progress_t) is not None
            and _num(now) is not None
        )
        gap_usable = raw_leader is not None and (
            (delta_src == GAP_OBSERVED and progress_fresh)
            or (
                delta_src == GAP_SIMULATED
                and evidence["progress"]["category"] == EVIDENCE_SIMULATED
            )
        )
        cars.append(
            {
                "vehicle_idx": idx,
                "active": active,
                "result_status": result,
                "in_pit": pit is not None and pit in (PIT_PITTING, PIT_IN_AREA),
                "pit_status": pit,
                "position": _int(row.get("position")) if _int(row.get("position")) else None,
                "position_source": pos_src,
                "gap_source": delta_src,
                "gap_usable": gap_usable,
                "delta_to_leader_ms": raw_leader,
                "delta_to_car_in_front_ms": raw_front,
                # Fresh UDP gap, or a synthetic elapsed-time gap. Estimates and stale rows stay null.
                "strategy_gap_to_leader_ms": raw_leader if gap_usable else None,
                "strategy_gap_to_car_in_front_ms": raw_front if gap_usable else None,
                "current_lap_num": _int(row.get("current_lap_num")),
                "last_lap_time_ms": _int(row.get("last_lap_time_ms")) or None,
                "total_distance_m": _num(row.get("total_distance_m")),
                "lap_distance_m": _num(row.get("lap_distance_m")),
                "num_pit_stops": _int(row.get("num_pit_stops")),
                "pit_lane_time_ms": _int(row.get("pit_lane_time_ms")),
                "pit_stop_timer_ms": _int(row.get("pit_stop_timer_ms")),
                "penalties": _int(row.get("penalties")),
                "compound_actual": actual if actual in KNOWN_COMPOUNDS else None,
                "compound_visual": visual if visual in KNOWN_COMPOUNDS else None,
                "tyre_age_laps": age,
                "fuel_in_tank": fuel if evidence["fuel"]["category"] in (EVIDENCE_OBSERVED, EVIDENCE_SIMULATED) else None,
                "speed": speed,
                "tyre_wear": wear if wear_present else None,
                "overtake_active": t2.get("overtake_active") if t2 else None,
                "ai_controlled": part.get("ai_controlled") if part else None,
                "your_telemetry": _telemetry_setting(part),
                "team_id": _int(part.get("team_id")) if part else None,
                "driver_id": _int(part.get("driver_id")) if part else None,
                "evidence": evidence,
            }
        )

    return {
        "provenance": provenance,
        "session_uid": uid,
        "session_time": now,
        "player_car_index": player,
        "safety_car_status": sc,
        "safety_car_status_name": sc_name,
        "num_safety_car_periods": _int(session.get("num_safety_car_periods")) if session else None,
        "num_virtual_safety_car_periods": _int(session.get("num_virtual_safety_car_periods")) if session else None,
        "num_red_flag_periods": _int(session.get("num_red_flag_periods")) if session else None,
        "pit_rejoin_position_game": _int(session.get("pit_rejoin_position")) if session else None,
        "weather_forecast": list(session.get("weather_forecast") or []) if session else [],
        "lap_positions": tel.get("lap_positions") or None,
        "cars": cars,
        "coverage": {
            "progress_cars": len(progress),
            "compound_cars": len(compounds),
            "participant_cars": len(participants),
            "history_cars": len(history),
            "opponent_cars": len(cars),
        },
    }


def neighbours_after_rejoin(
    snapshot: Mapping[str, Any],
    rejoin_position: int,
) -> Dict[str, Any]:
    """Cars immediately ahead/behind a predicted rejoin slot. Observed order only."""
    cars = [c for c in snapshot.get("cars") or [] if c.get("active") and c.get("position")]
    cars = sorted(cars, key=lambda c: int(c["position"]))
    ahead = [c for c in cars if int(c["position"]) < rejoin_position]
    behind = [c for c in cars if int(c["position"]) >= rejoin_position]
    return {
        "rejoin_position": rejoin_position,
        "ahead": ahead[-1] if ahead else None,
        "behind": behind[0] if behind else None,
        "cars_ahead": len(ahead),
        "cars_behind": len(behind),
        "evidence": _evidence(
            EVIDENCE_OBSERVED if cars else EVIDENCE_MISSING,
            "current race order, not a future traffic-loss prediction",
            "lap_data",
            snapshot.get("session_time"),
        ),
    }


def player_ml_must_not_import() -> Sequence[str]:
    """Basenames of player-only ML / live BOX modules that must not import this file."""
    return (
        "feature_builder.py",
        "lap_builder.py",
        "strategy_model.py",
        "strategy_sim.py",
        "ml_models.py",
        "decision_engine.py",
        "driver_dna.py",
        "personalized_ml.py",
        "ns1_validation.py",
        "driver_model_eval.py",
        "driver_model_lifecycle.py",
        "live_race_engineer.py",
    )
