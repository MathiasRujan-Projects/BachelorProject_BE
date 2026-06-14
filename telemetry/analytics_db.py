"""
Read time-series telemetry from MySQL for post-session analytics APIs.
"""
from __future__ import annotations

import os
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Tuple

from telemetry.parser import TRACK_ID_TO_NAME


def _connect_kwargs() -> Dict[str, Any]:
    return {
        "host": os.getenv("F1_MYSQL_HOST", "127.0.0.1"),
        "port": int(os.getenv("F1_MYSQL_PORT", "3306")),
        "user": os.getenv("F1_MYSQL_USER", "root"),
        "password": os.getenv("F1_MYSQL_PASSWORD", ""),
        "database": os.getenv("F1_MYSQL_DATABASE", "f1_telemetry"),
        "charset": "utf8mb4",
    }


def _downsample(rows: List[Any], max_points: int) -> List[Any]:
    if max_points < 1 or len(rows) <= max_points:
        return rows
    step = max(1, len(rows) // max_points)
    return rows[::step]


def _coerce_json_value(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    return v


def _coerce_point(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: _coerce_json_value(v) for k, v in row.items()}


def resolve_vehicle_idx(session_uid: int, vehicle_idx: int) -> Tuple[int, bool]:
    """
    If vehicle_idx < 0, use the car with the most driver_inputs rows for this session
    (player index is not always 0).
    """
    if vehicle_idx >= 0:
        return vehicle_idx, False

    import pymysql

    cfg = _connect_kwargs()
    conn = pymysql.connect(**cfg)
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT vehicle_idx, COUNT(*) AS c
            FROM driver_inputs
            WHERE session_uid = %s
            GROUP BY vehicle_idx
            ORDER BY c DESC
            LIMIT 1
            """,
            (session_uid,),
        )
        row = cur.fetchone()
        if row:
            return int(row[0]), True
        cur.execute(
            """
            SELECT vehicle_idx, COUNT(*) AS c
            FROM race_state
            WHERE session_uid = %s
            GROUP BY vehicle_idx
            ORDER BY c DESC
            LIMIT 1
            """,
            (session_uid,),
        )
        row2 = cur.fetchone()
        if row2:
            return int(row2[0]), True
        return 0, True
    finally:
        conn.close()


def _rows_to_relative_t(rows: List[Dict[str, Any]], time_key: str = "session_time") -> Tuple[List[Dict[str, Any]], float]:
    if not rows:
        return [], 0.0
    t0 = float(rows[0][time_key])
    out: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["t"] = round(float(d.pop(time_key)) - t0, 6)
        out.append(_coerce_point(d))
    out.sort(key=lambda x: float(x.get("t") or 0.0))
    return out, t0


def list_sessions(limit: int = 50) -> List[Dict[str, Any]]:
    import pymysql

    cfg = _connect_kwargs()
    conn = pymysql.connect(**cfg)
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT session_uid, COUNT(*) AS sample_count,
                   MIN(session_time) AS session_time_start,
                   MAX(session_time) AS session_time_end
            FROM driver_inputs
            GROUP BY session_uid
            ORDER BY session_time_end DESC
            LIMIT %s
            """,
            (limit,),
        )
        sessions: List[Dict[str, Any]] = []
        for row in cur.fetchall():
            su, n, t0, t1 = row
            sessions.append(
                {
                    "session_uid": str(int(su)),
                    "sample_count": int(n),
                    "session_time_start": float(t0) if t0 is not None else 0.0,
                    "session_time_end": float(t1) if t1 is not None else 0.0,
                }
            )
        cur.close()
        return sessions
    finally:
        conn.close()


def get_session_header_meta(session_uid: int) -> Dict[str, Any]:
    """Latest session_data row + aggregates from race_state."""
    import pymysql

    cfg = _connect_kwargs()
    conn = pymysql.connect(**cfg)
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT track_id, track_length, total_laps, weather, track_temperature, air_temperature,
                   session_type, session_time_left, session_duration, safety_car_status, session_time
            FROM session_data
            WHERE session_uid = %s
            ORDER BY session_time DESC
            LIMIT 1
            """,
            (session_uid,),
        )
        row = cur.fetchone()
        track_name = "Unknown"
        track_id = -1
        track_length = 0
        total_laps_cfg = 0
        weather = 0
        tr_temp = 0
        air_temp = 0
        if row:
            track_id = int(row[0])
            track_length = int(row[1])
            total_laps_cfg = int(row[2])
            weather = int(row[3])
            tr_temp = int(row[4])
            air_temp = int(row[5])
            track_name = TRACK_ID_TO_NAME.get(track_id, f"Track {track_id}")

        cur.execute(
            """
            SELECT MAX(lap_number), MAX(num_pit_stops)
            FROM race_state
            WHERE session_uid = %s
            """,
            (session_uid,),
        )
        mx = cur.fetchone()
        max_lap = int(mx[0] or 0) if mx else 0
        pit_stops = int(mx[1] or 0) if mx and mx[1] is not None else 0

        cur.close()
        return {
            "track_id": track_id,
            "track_name": track_name,
            "track_length_m": track_length,
            "total_laps_configured": total_laps_cfg,
            "weather": weather,
            "track_temperature_c": tr_temp,
            "air_temperature_c": air_temp,
            "max_lap_number_seen": max_lap,
            "pit_stops_end": pit_stops,
        }
    finally:
        conn.close()


def _fetch_table_series(
    session_uid: int,
    vehicle_idx: int,
    table: str,
    columns: Sequence[str],
    max_points: int,
) -> List[Dict[str, Any]]:
    import pymysql

    cols_sql = ", ".join(["session_time", *columns])
    cfg = _connect_kwargs()
    conn = pymysql.connect(**cfg)
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT {cols_sql} FROM {table} WHERE session_uid = %s AND vehicle_idx = %s ORDER BY session_time ASC",
            (session_uid, vehicle_idx),
        )
        raw = cur.fetchall()
        cur.close()
        names = ["session_time", *columns]
        rows = [dict(zip(names, r)) for r in raw]
        rows = _downsample(rows, max_points)
        return rows
    finally:
        conn.close()


def get_driver_inputs(session_uid: int, vehicle_idx: int, max_points: int) -> Dict[str, Any]:
    cols = (
        "speed",
        "throttle",
        "brake",
        "steer",
        "clutch",
        "gear",
        "engine_rpm",
        "drs",
        "suggested_gear",
        "frame_id",
    )
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    rows = _fetch_table_series(session_uid, vid, "driver_inputs", cols, max_points)
    series, t0 = _rows_to_relative_t(rows)
    return {
        "session_uid": str(session_uid),
        "vehicle_idx": vid,
        "vehicle_idx_auto": auto,
        "time_origin_session_time": t0,
        "points": series,
    }


def get_tyre_data(session_uid: int, vehicle_idx: int, max_points: int) -> Dict[str, Any]:
    cols = (
        "tyre_wear_fl",
        "tyre_wear_fr",
        "tyre_wear_rl",
        "tyre_wear_rr",
        "tyre_temp_surface_fl",
        "tyre_temp_surface_fr",
        "tyre_temp_surface_rl",
        "tyre_temp_surface_rr",
        "tyre_temp_inner_fl",
        "tyre_temp_inner_fr",
        "tyre_temp_inner_rl",
        "tyre_temp_inner_rr",
        "tyre_pressure_fl",
        "tyre_pressure_fr",
        "tyre_pressure_rl",
        "tyre_pressure_rr",
        "tyre_age_laps",
        "tyre_compound_actual",
        "tyre_compound_visual",
    )
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    rows = _fetch_table_series(session_uid, vid, "tyre_data", cols, max_points)
    series, t0 = _rows_to_relative_t(rows)
    return {
        "session_uid": str(session_uid),
        "vehicle_idx": vid,
        "vehicle_idx_auto": auto,
        "time_origin_session_time": t0,
        "points": series,
    }


def get_strategy_data(session_uid: int, vehicle_idx: int, max_points: int) -> Dict[str, Any]:
    cols = (
        "fuel_in_tank",
        "fuel_capacity",
        "fuel_remaining_laps",
        "fuel_mix",
        "ers_energy",
        "ers_deploy_mode",
        "ers_harvested_mguk",
        "ers_harvested_mguh",
        "ers_deployed_this_lap",
    )
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    rows = _fetch_table_series(session_uid, vid, "strategy_data", cols, max_points)
    series, t0 = _rows_to_relative_t(rows)
    return {
        "session_uid": str(session_uid),
        "vehicle_idx": vid,
        "vehicle_idx_auto": auto,
        "time_origin_session_time": t0,
        "points": series,
    }


def get_race_state(session_uid: int, vehicle_idx: int, max_points: int) -> Dict[str, Any]:
    cols = (
        "lap_number",
        "lap_distance",
        "total_distance",
        "current_lap_time",
        "last_lap_time",
        "sector",
        "position",
        "delta_to_car_in_front",
        "delta_to_leader",
        "pit_status",
        "num_pit_stops",
        "penalties",
        "warnings",
        "result_status",
        "driver_status",
    )
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    rows = _fetch_table_series(session_uid, vid, "race_state", cols, max_points)
    series, t0 = _rows_to_relative_t(rows)
    return {
        "session_uid": str(session_uid),
        "vehicle_idx": vid,
        "vehicle_idx_auto": auto,
        "time_origin_session_time": t0,
        "points": series,
    }


def get_car_motion(session_uid: int, vehicle_idx: int, max_points: int) -> Dict[str, Any]:
    cols = (
        "pos_x",
        "pos_y",
        "pos_z",
        "vel_x",
        "vel_y",
        "vel_z",
        "g_force_lat",
        "g_force_long",
        "g_force_vert",
        "yaw",
        "pitch",
        "roll",
    )
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    rows = _fetch_table_series(session_uid, vid, "car_motion", cols, max_points)
    series, t0 = _rows_to_relative_t(rows)
    return {
        "session_uid": str(session_uid),
        "vehicle_idx": vid,
        "vehicle_idx_auto": auto,
        "time_origin_session_time": t0,
        "points": series,
    }


def compute_summary(session_uid: int, vehicle_idx: int) -> Dict[str, Any]:
    """Aggregates from DB (full rows, downsampled only for motion)."""
    import pymysql

    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    vehicle_idx = vid

    meta = get_session_header_meta(session_uid)
    cfg = _connect_kwargs()
    conn = pymysql.connect(**cfg)
    try:
        cur = conn.cursor()

        cur.execute(
            """
            SELECT last_lap_time, lap_number, session_time
            FROM race_state
            WHERE session_uid = %s AND vehicle_idx = %s AND last_lap_time > 0
            ORDER BY session_time ASC
            """,
            (session_uid, vehicle_idx),
        )
        lap_rows = cur.fetchall()
        lap_times_ms: List[int] = []
        last_seen: Dict[int, int] = {}
        for last_ms, lap_num, _st in lap_rows:
            ln = int(lap_num)
            lm = int(last_ms)
            if ln > 0 and lm > 0:
                last_seen[ln] = lm
        lap_times_ms = [last_seen[k] for k in sorted(last_seen.keys()) if k >= 2]

        best_lap_ms = min(lap_times_ms) if lap_times_ms else None
        avg_lap_ms = int(sum(lap_times_ms) / len(lap_times_ms)) if lap_times_ms else None

        cur.execute(
            """
            SELECT tyre_wear_fl, tyre_wear_fr, tyre_wear_rl, tyre_wear_rr, session_time
            FROM tyre_data
            WHERE session_uid = %s AND vehicle_idx = %s
              AND tyre_wear_fl IS NOT NULL
            ORDER BY session_time ASC
            """,
            (session_uid, vehicle_idx),
        )
        tw = cur.fetchall()
        wear_deg_per_hour: Optional[float] = None
        if len(tw) >= 2:
            t_start = float(tw[0][4])
            t_end = float(tw[-1][4])
            dt_h = (t_end - t_start) / 3600.0
            if dt_h > 1e-6:
                avg_start = sum(float(tw[0][i] or 0) for i in range(4)) / 4.0
                avg_end = sum(float(tw[-1][i] or 0) for i in range(4)) / 4.0
                wear_deg_per_hour = round((avg_end - avg_start) / dt_h, 4)

        cur.execute(
            """
            SELECT fuel_in_tank, session_time
            FROM strategy_data
            WHERE session_uid = %s AND vehicle_idx = %s
            ORDER BY session_time ASC
            """,
            (session_uid, vehicle_idx),
        )
        fu = cur.fetchall()
        fuel_per_lap: Optional[float] = None
        if len(fu) >= 2:
            first_tank = float(fu[0][0] or 0)
            last_tank = float(fu[-1][0] or 0)
            ml = int(meta.get("max_lap_number_seen") or 0)
            if ml > 1 and first_tank > last_tank:
                fuel_per_lap = round((first_tank - last_tank) / (ml - 1), 4)

        cur.execute(
            "SELECT MAX(num_pit_stops) FROM race_state WHERE session_uid = %s AND vehicle_idx = %s",
            (session_uid, vehicle_idx),
        )
        pit_row = cur.fetchone()
        pit_max = int(pit_row[0] or 0) if pit_row and pit_row[0] is not None else 0

        cur.execute(
            """
            SELECT ers_deploy_mode, COUNT(*) AS c
            FROM strategy_data
            WHERE session_uid = %s AND vehicle_idx = %s
            GROUP BY ers_deploy_mode
            """,
            (session_uid, vehicle_idx),
        )
        ers_counts = {int(r[0]): int(r[1]) for r in cur.fetchall()}

        cur.close()

        fastest_lap_num: Optional[int] = None
        if lap_times_ms and best_lap_ms:
            for ln, ms in last_seen.items():
                if ms == best_lap_ms:
                    fastest_lap_num = ln
                    break

        return {
            **meta,
            "session_uid": str(session_uid),
            "vehicle_idx": vehicle_idx,
            "vehicle_idx_auto": auto,
            "best_lap_ms": best_lap_ms,
            "average_lap_ms": avg_lap_ms,
            "lap_times_ms_sample": lap_times_ms[-20:],
            "fastest_lap_number": fastest_lap_num,
            "tyre_wear_rate_avg_per_hour": wear_deg_per_hour,
            "fuel_used_per_lap_kg_approx": fuel_per_lap,
            "pit_stops": pit_max,
            "ers_deploy_mode_counts": ers_counts,
        }
    finally:
        conn.close()
