"""
Read time-series telemetry from Timescale/Postgres for post-session analytics APIs.

Uses F1_PG_* (same as lap_builder / Live Race Engineer). Response shapes stay
the same as the MySQL-era dashboard client.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Tuple

from telemetry.lap_builder import connect
from telemetry.parser import TRACK_ID_TO_NAME

_PG_TABLES = {
    "driver_inputs": "driver_input",
    "driver_input": "driver_input",
    "tyre_data": "tyre_state",
    "tyre_state": "tyre_state",
    "strategy_data": "strategy_state",
    "strategy_state": "strategy_state",
    "race_state": "race_state",
    "car_motion": "car_motion",
}


def _connect():
    return connect()


def _downsample(rows: List[Any], max_points: int) -> List[Any]:
    if max_points < 1 or len(rows) <= max_points:
        return rows
    step = max(1, len(rows) // max_points)
    return rows[::step]


def _merge_frames(
    rows: Sequence[Dict[str, Any]], names: Sequence[str], time_key: str = "session_time"
) -> List[Dict[str, Any]]:
    """One complete sample per timestamp: tyre_state stores each packet as its own
    partial row (and wear only every other frame), so rows are merged and the last
    known value of every column is carried forward before downsampling."""
    merged: List[Dict[str, Any]] = []
    last: Dict[str, Any] = dict.fromkeys(names)
    for row in rows:
        if merged and merged[-1][time_key] == row[time_key]:
            cur = merged[-1]
        else:
            cur = dict(last)
            merged.append(cur)
        for k, v in row.items():
            if v is not None:
                cur[k] = v
        last = cur
    return merged


def _coerce_json_value(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    return v


def _coerce_point(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: _coerce_json_value(v) for k, v in row.items()}


def resolve_vehicle_idx(session_uid: int, vehicle_idx: int) -> Tuple[int, bool]:
    """
    If vehicle_idx < 0, use the car with the most driver_input rows for this session
    (player index is not always 0).
    """
    if vehicle_idx >= 0:
        return vehicle_idx, False

    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT vehicle_idx, COUNT(*) AS c
                FROM driver_input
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


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def list_sessions(limit: int = 50) -> List[Dict[str, Any]]:
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT session_uid, sample_count, session_time_start, session_time_end,
                       track_id, session_type, first_seen_at, last_seen_at, total_laps_configured
                FROM (
                  SELECT
                    s.session_uid,
                    COALESCE(d.sample_count, 0)::bigint AS sample_count,
                    COALESCE(s.first_session_time, d.t0, 0) AS session_time_start,
                    COALESCE(s.last_session_time, d.t1, 0) AS session_time_end,
                    s.last_seen_at AS ord_ts,
                    s.track_id,
                    s.session_type,
                    s.first_seen_at,
                    s.last_seen_at,
                    s.total_laps_configured
                  FROM session s
                  LEFT JOIN (
                    SELECT session_uid, COUNT(*) AS sample_count,
                           MIN(session_time) AS t0, MAX(session_time) AS t1
                    FROM driver_input
                    GROUP BY session_uid
                  ) d ON d.session_uid = s.session_uid
                  UNION ALL
                  SELECT
                    d.session_uid,
                    d.sample_count,
                    d.t0,
                    d.t1,
                    d.last_created,
                    NULL, NULL, NULL, NULL, NULL
                  FROM (
                    SELECT session_uid, COUNT(*) AS sample_count,
                           MIN(session_time) AS t0, MAX(session_time) AS t1,
                           MAX(created_at) AS last_created
                    FROM driver_input
                    GROUP BY session_uid
                  ) d
                  WHERE NOT EXISTS (
                    SELECT 1 FROM session s WHERE s.session_uid = d.session_uid
                  )
                ) listed
                ORDER BY ord_ts DESC NULLS LAST
                LIMIT %s
                """,
                (limit,),
            )
            rows = cur.fetchall()
        sessions: List[Dict[str, Any]] = []
        for row in rows:
            su, n, t0, t1, track_id, session_type, first_seen, last_seen, laps = row
            tid = int(track_id) if track_id is not None else None
            sessions.append(
                {
                    "session_uid": str(int(su)),
                    "sample_count": int(n),
                    "session_time_start": float(t0) if t0 is not None else 0.0,
                    "session_time_end": float(t1) if t1 is not None else 0.0,
                    "track_id": tid,
                    "track_name": TRACK_ID_TO_NAME.get(tid, "Unknown track") if tid is not None else "Unknown track",
                    "session_type": int(session_type) if session_type is not None else None,
                    "first_seen_at": _iso(first_seen),
                    "last_seen_at": _iso(last_seen),
                    "total_laps_configured": int(laps) if laps is not None else None,
                }
            )
        return sessions
    finally:
        conn.close()


_ORPHAN_TABLES = (
    "recommendations",
    "session_summary",
    "setup_adjust",
    "car_setup",
    "session_event",
    "car_damage",
    "car_motion",
    "strategy_state",
    "tyre_state",
    "race_state",
    "driver_input",
    "session_condition",
    "session_participant",
)


def delete_session(session_uid: int) -> Optional[Dict[str, Any]]:
    """Remove one session and cascaded telemetry. None if the uid is not stored."""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM driver_input WHERE session_uid = %s", (session_uid,))
            samples = int(cur.fetchone()[0])
            cur.execute("SELECT 1 FROM session WHERE session_uid = %s LIMIT 1", (session_uid,))
            has_session = cur.fetchone() is not None
            if not has_session and samples == 0:
                cur.execute("SELECT 1 FROM race_state WHERE session_uid = %s LIMIT 1", (session_uid,))
                if cur.fetchone() is None:
                    return None
            if has_session:
                cur.execute("DELETE FROM session WHERE session_uid = %s", (session_uid,))
            else:
                cur.execute(
                    """
                    DELETE FROM lap_feature
                    WHERE lap_id IN (SELECT lap_id FROM lap WHERE session_uid = %s)
                    """,
                    (session_uid,),
                )
                cur.execute("DELETE FROM lap WHERE session_uid = %s", (session_uid,))
                for table in _ORPHAN_TABLES:
                    cur.execute(f"DELETE FROM {table} WHERE session_uid = %s", (session_uid,))
        return {
            "ok": True,
            "deleted": samples,
            "session_uid": str(session_uid),
        }
    finally:
        conn.close()


def get_session_header_meta(session_uid: int) -> Dict[str, Any]:
    """Latest session + session_condition row + aggregates from race_state."""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.track_id, t.length_m, s.total_laps_configured
                FROM session s
                LEFT JOIN track t ON t.track_id = s.track_id
                WHERE s.session_uid = %s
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
                if row[0] is not None:
                    track_id = int(row[0])
                    track_name = TRACK_ID_TO_NAME.get(track_id, f"Track {track_id}")
                if row[1] is not None:
                    track_length = int(row[1])
                if row[2] is not None:
                    total_laps_cfg = int(row[2])

            cur.execute(
                """
                SELECT weather, track_temperature, air_temperature
                FROM session_condition
                WHERE session_uid = %s
                ORDER BY session_time DESC
                LIMIT 1
                """,
                (session_uid,),
            )
            cond = cur.fetchone()
            if cond:
                weather = int(cond[0] or 0)
                tr_temp = int(cond[1] or 0)
                air_temp = int(cond[2] or 0)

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
    t_min: Optional[float] = None,
    t_max: Optional[float] = None,
) -> List[Dict[str, Any]]:
    pg_table = _PG_TABLES.get(table)
    if not pg_table:
        raise ValueError(f"unknown analytics table: {table}")
    cols_sql = ", ".join(["session_time", *columns])
    where = "WHERE session_uid = %s AND vehicle_idx = %s"
    params: List[Any] = [session_uid, vehicle_idx]
    if t_min is not None:
        where += " AND session_time >= %s"
        params.append(t_min)
    if t_max is not None:
        where += " AND session_time <= %s"
        params.append(t_max)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {cols_sql} FROM {pg_table} {where} ORDER BY session_time ASC",
                tuple(params),
            )
            raw = cur.fetchall()
        names = ["session_time", *columns]
        rows = _merge_frames([dict(zip(names, r)) for r in raw], names)
        rows = _downsample(rows, max_points)
        return rows
    finally:
        conn.close()


def get_driver_inputs(
    session_uid: int,
    vehicle_idx: int,
    max_points: int,
    t_min: Optional[float] = None,
    t_max: Optional[float] = None,
) -> Dict[str, Any]:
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
    rows = _fetch_table_series(session_uid, vid, "driver_inputs", cols, max_points, t_min, t_max)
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


_SAFETY_CAR_PERIODS = {1: "safety_car", 2: "virtual_safety_car", 3: "formation_safety_car"}
_PERIOD_LABELS = {
    "safety_car": "Safety car",
    "virtual_safety_car": "Virtual safety car",
    "formation_safety_car": "Formation lap",
    "red_flag": "Red flag",
    "yellow": "Yellow flag",
}
_PENALTY_LABELS = {
    0: "Drive-through",
    1: "Stop-go",
    2: "Grid penalty",
    4: "Time penalty",
    5: "Warning",
    6: "Disqualified",
    10: "Lap invalidated",
    11: "Previous lap invalidated",
    17: "Black flag",
}


def _lap_at(laps: Sequence[Tuple[int, float, float]], t: float) -> Optional[int]:
    for lap, start, end in laps:
        if start <= t <= end:
            return lap
    return None


def _collapse_periods(
    samples: Sequence[Tuple[float, int]],
    kinds: Dict[int, str],
    session_end: float,
) -> List[Dict[str, Any]]:
    periods: List[Dict[str, Any]] = []
    status, start = 0, 0.0
    for t, s in [*samples, (session_end, 0)]:
        s = int(s or 0)
        if s == status:
            continue
        if status in kinds and t > start:
            periods.append({"kind": kinds[status], "start": start, "end": t})
        status, start = s, t
    return periods


def build_race_events(
    safety_car: Sequence[Tuple[float, int]],
    events: Sequence[Tuple[float, str, Optional[int], Optional[Dict[str, Any]]]],
    laps: Sequence[Tuple[int, float, float]],
    player_idx: int,
    session_end: float,
    sector_flags: Sequence[Tuple[float, int]] = (),
) -> Dict[str, List[Dict[str, Any]]]:
    """Shaded periods (safety car, yellow, red flag) and point markers in session_time.

    A red flag runs until the next lights out: the game skips the stoppage itself,
    so session_time jumps forward and there is no telemetry in between.
    """
    periods: List[Dict[str, Any]] = _collapse_periods(safety_car, _SAFETY_CAR_PERIODS, session_end)
    yellow = [(t, 3 if int(flag or 0) >= 3 else 0) for t, flag in sector_flags]
    periods.extend(_collapse_periods(yellow, {3: "yellow"}, session_end))

    lights_out = sorted(t for t, code, _, _ in events if code == "LGOT")
    markers: List[Dict[str, Any]] = []
    for t, code, vehicle, details in sorted(events, key=lambda e: e[0]):
        if code == "RDFL":
            end = next((x for x in lights_out if x > t), session_end)
            periods.append({"kind": "red_flag", "start": t, "end": end})
        elif code == "LGOT":
            restart = any(p["kind"] == "red_flag" and abs(float(p["end"]) - t) < 0.05 for p in periods)
            markers.append(
                {
                    "kind": "restart" if restart else "lights_out",
                    "t": t,
                    "label": "Restart" if restart else "Lights out",
                }
            )
        elif code == "CHQF":
            markers.append({"kind": "chequered", "t": t, "label": "Chequered flag"})
        elif code == "PENA" and vehicle == player_idx:
            label = _PENALTY_LABELS.get(int((details or {}).get("penalty_type", -1)))
            if label:
                markers.append({"kind": "penalty", "t": t, "label": label})

    for item in periods:
        item["lap"] = _lap_at(laps, item["start"])
        item["label"] = _PERIOD_LABELS.get(str(item["kind"]), str(item["kind"]).replace("_", " ").title())
    for item in markers:
        item["lap"] = _lap_at(laps, item["t"])
    periods.sort(key=lambda p: p["start"])
    return {"periods": periods, "markers": markers}


def get_race_events(session_uid: int, vehicle_idx: int) -> Dict[str, Any]:
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT session_time, safety_car_status, "
                "GREATEST(sector1_flag, sector2_flag, sector3_flag) "
                "FROM session_condition "
                "WHERE session_uid = %s ORDER BY session_time, created_at",
                (session_uid,),
            )
            condition_rows = cur.fetchall()
            safety_car = [(float(t), int(s or 0)) for t, s, _ in condition_rows]
            sector_flags = [(float(t), int(f or 0)) for t, _, f in condition_rows]
            cur.execute(
                "SELECT session_time, event_type, vehicle_idx, event_details FROM session_event "
                "WHERE session_uid = %s AND event_type IN ('RDFL', 'LGOT', 'CHQF', 'PENA') "
                "ORDER BY session_time",
                (session_uid,),
            )
            events = [(float(t), code, v, d) for t, code, v, d in cur.fetchall()]
            cur.execute(
                "SELECT lap_number, session_time_start, session_time_end FROM lap "
                "WHERE session_uid = %s AND vehicle_idx = %s AND session_time_start IS NOT NULL "
                "ORDER BY lap_number",
                (session_uid, vid),
            )
            laps = [(int(n), float(a), float(b)) for n, a, b in cur.fetchall() if b is not None]
            cur.execute(
                "SELECT MAX(session_time) FROM race_state WHERE session_uid = %s AND vehicle_idx = %s",
                (session_uid, vid),
            )
            end = cur.fetchone()[0]
    finally:
        conn.close()
    session_end = float(end) if end is not None else (safety_car[-1][0] if safety_car else 0.0)
    return {
        "session_uid": str(session_uid),
        "vehicle_idx": vid,
        "vehicle_idx_auto": auto,
        **build_race_events(safety_car, events, laps, vid, session_end, sector_flags),
    }


def compute_summary(session_uid: int, vehicle_idx: int) -> Dict[str, Any]:
    """Aggregates from DB (full rows, downsampled only for motion)."""
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    vehicle_idx = vid

    meta = get_session_header_meta(session_uid)
    conn = _connect()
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
            FROM tyre_state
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
            FROM strategy_state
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
            FROM strategy_state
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
