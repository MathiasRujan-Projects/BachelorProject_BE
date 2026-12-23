from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from telemetry.mysql_sink import parsed_to_db_rows

_UDP_FIELD_MAP = {
    "vehicle_idx": "car_idx",
    "delta_to_car_in_front": "delta_to_car_in_front",
    "delta_to_leader": "delta_to_leader",
    "tyre_age_laps": "tyre_age_laps",
    "tyre_compound_actual": "tyre_compound_actual",
    "tyre_compound_visual": "tyre_compound_visual",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _session_uid_str(parsed: dict[str, Any]) -> str:
    uid = parsed.get("session_uid")
    if uid is None:
        return ""
    return str(uid)


def _player_compound(parsed: dict[str, Any], player_idx: int) -> dict[str, Any]:
    for entry in parsed.get("cars_compounds") or []:
        if isinstance(entry, dict) and int(entry.get("index", -1)) == int(player_idx):
            return entry
    return {}


def _apply_player_tyre_patch(merged: dict[str, Any], parsed: dict[str, Any], player_idx: int) -> None:
    tyre: dict[str, Any] = {}
    td = parsed.get("tyre_data")
    if isinstance(td, dict):
        tyre.update(td)
    ts = parsed.get("tyre_status")
    if isinstance(ts, dict):
        tyre.update(ts)
    tw = parsed.get("tyre_wear_partial")
    if isinstance(tw, dict):
        tyre.update(tw)
    comp = _player_compound(parsed, player_idx)
    if comp.get("tyres_age_laps") is not None:
        tyre.setdefault("tyre_age_laps", comp.get("tyres_age_laps"))
    if comp.get("tyre_compound_actual") is not None:
        tyre.setdefault("tyre_compound_actual", comp.get("tyre_compound_actual"))
    if comp.get("tyre_compound_visual") is not None:
        tyre.setdefault("tyre_compound_visual", comp.get("tyre_compound_visual"))
    for key, value in tyre.items():
        if value is not None:
            merged.setdefault(key, value)


def _merge_mysql_rows(parsed: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for table, row in parsed_to_db_rows(parsed):
        if table == "participants":
            continue
        for key, value in row.items():
            if key in ("session_uid",):
                continue
            target = _UDP_FIELD_MAP.get(key, key)
            if value is not None:
                merged[target] = value
    rs = parsed.get("race_state")
    if isinstance(rs, dict):
        for key, value in rs.items():
            if value is not None and key not in merged:
                merged[key] = value
    merged.setdefault("frame_id", parsed.get("frame_identifier"))
    merged.setdefault("session_time", parsed.get("session_time"))
    return merged


def player_udp_row(
    parsed: dict[str, Any],
    *,
    user_id: str,
    session_id: str,
    player_idx: int,
) -> Optional[dict[str, Any]]:
    """One combined row for the player car from the current parse."""
    if not session_id:
        return None
    merged = _merge_mysql_rows(parsed)
    car = merged.get("car_idx", merged.get("vehicle_idx"))
    if car is not None and int(car) != int(player_idx):
        return None
    has_core = any(
        key in parsed
        for key in (
            "race_state",
            "driver_inputs",
            "lap",
            "car_motion",
            "tyre_data",
            "tyre_status",
            "cars_compounds",
            "car_damage",
            "tyre_wear_partial",
        )
    )
    if not has_core:
        return None
    merged["car_idx"] = int(player_idx)
    _apply_player_tyre_patch(merged, parsed, player_idx)
    row = {
        "user_id": user_id,
        "session_id": session_id,
        "session_uid": _session_uid_str(parsed),
        "received_at": _utc_now(),
    }
    colnames = (
        "car_idx",
        "frame_id",
        "session_time",
        "lap_number",
        "sector",
        "lap_distance",
        "total_distance",
        "current_lap_time",
        "last_lap_time",
        "delta_to_car_in_front",
        "delta_to_leader",
        "pit_status",
        "num_pit_stops",
        "penalties",
        "warnings",
        "driver_status",
        "result_status",
        "speed",
        "throttle",
        "brake",
        "steer",
        "clutch",
        "gear",
        "engine_rpm",
        "drs",
        "fuel_in_tank",
        "fuel_remaining_laps",
        "ers_energy",
        "tyre_wear_fl",
        "tyre_wear_fr",
        "tyre_wear_rl",
        "tyre_wear_rr",
        "tyre_temp_surface_fl",
        "tyre_temp_surface_fr",
        "tyre_temp_surface_rl",
        "tyre_temp_surface_rr",
        "tyre_pressure_fl",
        "tyre_pressure_fr",
        "tyre_pressure_rl",
        "tyre_pressure_rr",
        "tyre_age_laps",
        "tyre_compound_actual",
        "tyre_compound_visual",
        "front_wing_damage",
        "rear_wing_damage",
        "pos_x",
        "pos_y",
        "pos_z",
        "g_force_lat",
        "g_force_long",
        "g_force_vert",
        "position",
    )
    for col in colnames:
        row[col] = merged.get(col)
    if row.get("frame_id") is None and row.get("session_time") is None:
        return None
    from telemetry.userdb.config import store_full_extra_json

    if store_full_extra_json():
        extras = {k: v for k, v in parsed.items() if k not in ("participants", "cars_progress")}
        row["extra_json"] = json.dumps(extras, default=str) if extras else None
    else:
        row["extra_json"] = json.dumps(
            {
                "packet_types": sorted(k for k in parsed if k not in ("participants", "cars_progress")),
                "frame_id": merged.get("frame_id"),
            },
            default=str,
        )
    return row


def opponent_udp_rows(
    parsed: dict[str, Any],
    *,
    user_id: str,
    session_id: str,
    player_idx: int,
) -> list[dict[str, Any]]:
    """Per-car rows from ``cars_progress`` (lap data packet)."""
    cars = parsed.get("cars_progress")
    if not isinstance(cars, list) or not session_id:
        return []
    compounds: dict[int, dict[str, Any]] = {}
    for entry in parsed.get("cars_compounds") or []:
        if isinstance(entry, dict) and entry.get("index") is not None:
            compounds[int(entry["index"])] = entry
    frame_id = parsed.get("frame_identifier")
    session_time = parsed.get("session_time")
    received = _utc_now()
    uid = _session_uid_str(parsed)
    out: list[dict[str, Any]] = []
    for car in cars:
        if not isinstance(car, dict):
            continue
        idx = car.get("index")
        if idx is None or int(idx) == int(player_idx):
            continue
        if int(car.get("result_status") or 0) < 2:
            continue
        comp = compounds.get(int(idx), {})
        row = {
            "user_id": user_id,
            "session_id": session_id,
            "session_uid": uid,
            "car_idx": int(idx),
            "frame_id": frame_id,
            "session_time": session_time,
            "received_at": received,
            "lap_number": car.get("current_lap_num"),
            "sector": None,
            "lap_distance": car.get("lap_distance_m"),
            "total_distance": car.get("total_distance_m"),
            "current_lap_time": None,
            "last_lap_time": car.get("last_lap_time_ms"),
            "delta_to_car_in_front": car.get("delta_to_car_in_front_ms"),
            "delta_to_leader": car.get("delta_to_leader_ms"),
            "pit_status": car.get("pit_status"),
            "num_pit_stops": car.get("num_pit_stops"),
            "penalties": car.get("penalties"),
            "warnings": None,
            "driver_status": car.get("driver_status"),
            "result_status": car.get("result_status"),
            "position": car.get("position"),
            "tyre_compound_actual": comp.get("tyre_compound_actual"),
            "tyre_compound_visual": comp.get("tyre_compound_visual"),
            "tyre_age_laps": comp.get("tyres_age_laps"),
            "extra_json": None,
        }
        out.append(row)
    return out


def participant_car_rows(
    parsed: dict[str, Any],
    *,
    session_id: str,
    player_idx: int,
) -> list[dict[str, Any]]:
    participants = parsed.get("participants")
    if not isinstance(participants, list):
        return []
    rows: list[dict[str, Any]] = []
    for pr in participants:
        if not isinstance(pr, dict):
            continue
        idx = pr.get("vehicle_idx", pr.get("index"))
        if idx is None:
            continue
        idx = int(idx)
        rows.append(
            {
                "session_id": session_id,
                "car_idx": idx,
                "driver_id": pr.get("driver_id"),
                "name": (pr.get("name") or "")[:64] or None,
                "team_id": pr.get("team_id"),
                "is_player": 1 if idx == player_idx else 0,
            }
        )
    return rows


def summary_rows_from_parsed(
    parsed: dict[str, Any],
    *,
    session_id: str,
    player_idx: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Lap, sector, and stint summaries from session history / classification."""
    laps: list[dict[str, Any]] = []
    sectors: list[dict[str, Any]] = []
    stints: list[dict[str, Any]] = []
    rs = parsed.get("race_state") if isinstance(parsed.get("race_state"), dict) else {}
    tyre = parsed.get("tyre_data") if isinstance(parsed.get("tyre_data"), dict) else {}
    history = parsed.get("session_history")
    if isinstance(history, dict):
        car_idx = int(history.get("car_idx", player_idx))
        try:
            completed_count = int(history.get("num_laps") or 0)
        except (TypeError, ValueError):
            completed_count = 0
        for lap in history.get("laps") or []:
            if not isinstance(lap, dict):
                continue
            ln = int(lap.get("lap_number") or 0)
            row = {
                "session_id": session_id,
                "car_idx": car_idx,
                "lap_number": ln,
                "lap_time_ms": lap.get("lap_time_ms"),
                "sector1_ms": lap.get("sector1_ms"),
                "sector2_ms": lap.get("sector2_ms"),
                "sector3_ms": lap.get("sector3_ms"),
                "lap_valid_flags": lap.get("lap_valid_flags"),
            }
            if car_idx == player_idx and ln == completed_count and completed_count > 0:
                pos = rs.get("position")
                if pos is not None:
                    row["position_end"] = pos
                ts = parsed.get("tyre_status")
                if isinstance(ts, dict):
                    tyre = {**tyre, **{k: v for k, v in ts.items() if v is not None}}
                comp_entry = _player_compound(parsed, car_idx)
                if comp_entry.get("tyre_compound_visual") is not None:
                    row["compound_visual"] = comp_entry.get("tyre_compound_visual")
                elif tyre.get("tyre_compound_visual") is not None:
                    row["compound_visual"] = tyre.get("tyre_compound_visual")
                if comp_entry.get("tyre_compound_actual") is not None:
                    row["compound_actual"] = comp_entry.get("tyre_compound_actual")
                elif tyre.get("tyre_compound_actual") is not None:
                    row["compound_actual"] = tyre.get("tyre_compound_actual")
                if comp_entry.get("tyres_age_laps") is not None:
                    row["tyre_age_end"] = comp_entry.get("tyres_age_laps")
                elif tyre.get("tyre_age_laps") is not None:
                    row["tyre_age_end"] = tyre.get("tyre_age_laps")
                pit_status = rs.get("pit_status")
                if pit_status is not None:
                    row["pitted"] = 1 if int(pit_status) > 0 else 0
            laps.append(row)
            for sec, key in ((1, "sector1_ms"), (2, "sector2_ms"), (3, "sector3_ms")):
                ms = lap.get(key)
                if ms is not None:
                    sectors.append(
                        {
                            "session_id": session_id,
                            "car_idx": car_idx,
                            "lap_number": ln,
                            "sector": sec,
                            "sector_time_ms": ms,
                        }
                    )
        prev_end: Optional[int] = None
        for stint in sorted(
            (s for s in (history.get("stints") or []) if isinstance(s, dict)),
            key=lambda s: int(s.get("stint_idx") or 0),
        ):
            start_lap = stint.get("start_lap")
            try:
                end_lap = stint.get("end_lap")
                end_i = int(end_lap) if end_lap is not None else None
            except (TypeError, ValueError):
                end_i = None
            if start_lap is None:
                start_lap = 1 if prev_end is None else int(prev_end) + 1
            stints.append(
                {
                    "session_id": session_id,
                    "car_idx": car_idx,
                    "stint_idx": int(stint.get("stint_idx") or 0),
                    "start_lap": start_lap,
                    "end_lap": stint.get("end_lap"),
                    "compound_actual": stint.get("compound_actual"),
                    "compound_visual": stint.get("compound_visual"),
                    "source": "history",
                }
            )
            if end_i is not None:
                prev_end = end_i
    progress = parsed.get("cars_progress")
    compounds: dict[int, dict[str, Any]] = {}
    for entry in parsed.get("cars_compounds") or []:
        if isinstance(entry, dict) and entry.get("index") is not None:
            compounds[int(entry["index"])] = entry
    if isinstance(progress, list):
        for car in progress:
            if not isinstance(car, dict):
                continue
            idx = car.get("index")
            ln = car.get("current_lap_num")
            if idx is None or ln is None:
                continue
            comp = compounds.get(int(idx), {})
            try:
                cln = int(ln)
            except (TypeError, ValueError):
                continue
            completed_ln = cln - 1 if cln > 1 and int(car.get("last_lap_time_ms") or 0) > 0 else cln
            if completed_ln <= 0:
                continue
            laps.append(
                {
                    "session_id": session_id,
                    "car_idx": int(idx),
                    "lap_number": int(completed_ln),
                    "position_end": car.get("position"),
                    "compound_actual": comp.get("tyre_compound_actual"),
                    "compound_visual": comp.get("tyre_compound_visual"),
                    "tyre_age_end": comp.get("tyres_age_laps") or car.get("tyre_age_laps"),
                    "pitted": 1 if int(car.get("pit_status") or 0) > 0 else 0,
                    "source": "live_progress",
                }
            )
    fc = parsed.get("final_classification")
    if isinstance(fc, dict):
        for car in fc.get("cars") or []:
            if not isinstance(car, dict):
                continue
            idx = car.get("index")
            if idx is None:
                continue
            laps.append(
                {
                    "session_id": session_id,
                    "car_idx": int(idx),
                    "lap_number": int(car.get("num_laps") or 0),
                    "lap_time_ms": car.get("best_lap_time_ms"),
                    "position_end": car.get("position"),
                    "pitted": None,
                }
            )
    return laps, sectors, stints