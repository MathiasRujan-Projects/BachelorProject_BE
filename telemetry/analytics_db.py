"""
Read telemetry from PostgreSQL for post-session analytics APIs.

All MySQL dependencies have been replaced with psycopg3.
Table name changes vs the old MySQL schema:
    driver_inputs  → driver_input
    tyre_data      → tyre_state
    strategy_data  → strategy_state
    session_data   → session (static) + session_condition (environmental)
    events         → session_event
    race_state     → race_state       (unchanged)
    car_motion     → car_motion       (unchanged)
    car_damage     → car_damage       (unchanged)

Connections are taken from the shared psycopg3 pool defined in pg_pool.py.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from telemetry.parser import TRACK_ID_TO_NAME, session_uid_to_api_str
from telemetry.pg_pool import get_pool

# F1 25/26 UDP sessionType. Older titles used a shorter 0–13 map.
SESSION_TYPE_NAMES: Dict[int, str] = {
    0: "Unknown",
    1: "Practice 1",
    2: "Practice 2",
    3: "Practice 3",
    4: "Short practice",
    5: "Q1",
    6: "Q2",
    7: "Q3",
    8: "Short quali",
    9: "One-shot quali",
    10: "Sprint shootout 1",
    11: "Sprint shootout 2",
    12: "Sprint shootout 3",
    13: "Short sprint shootout",
    14: "One-shot sprint shootout",
    15: "Race",
    16: "Race 2",
    17: "Race 3",
    18: "Time trial",
}

TYRE_COMPOUND_NAMES: Dict[int, str] = {
    7: "Intermediate",
    8: "Wet",
    16: "C5",
    17: "C4",
    18: "C3",
    19: "C2",
    20: "C1",
    21: "C0",
}

WEATHER_NAMES: Dict[int, str] = {
    0: "Clear",
    1: "Light cloud",
    2: "Overcast",
    3: "Light rain",
    4: "Heavy rain",
    5: "Storm",
}

# Old MySQL-era table names still used by callers map onto the Timescale tables.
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


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _downsample(
    rows: List[Any], max_points: int, time_key: str = "session_time"
) -> List[Any]:
    """Reduce a series to about max_points without aliasing sparse columns.

    Wear, surface temp, and compound arrive on separate F1 UDP packets and are
    stored as partial tyre_state rows. Index stride (every Nth row) locks onto
    one packet type at a time, so charts look empty even when the data exists.

    Bucket by session_time and coalesce non-null fields so each plotted point
    carries whatever was seen in that window.
    """
    if max_points < 1 or len(rows) <= max_points:
        return rows
    first = rows[0]
    if not isinstance(first, dict) or time_key not in first:
        step = max(1, len(rows) // max_points)
        return rows[::step]

    t0 = float(first[time_key])
    t1 = float(rows[-1][time_key])
    span = t1 - t0
    if span <= 0:
        merged = dict(first)
        for r in rows[1:]:
            for k, v in r.items():
                if v is not None:
                    merged[k] = v
        return [merged]

    out: List[Dict[str, Any]] = []
    bucket: Optional[Dict[str, Any]] = None
    bucket_idx = -1
    n = max_points
    for r in rows:
        idx = min(n - 1, int((float(r[time_key]) - t0) / span * n))
        if bucket is None or idx != bucket_idx:
            if bucket is not None:
                out.append(bucket)
            bucket = dict(r)
            bucket_idx = idx
            continue
        for k, v in r.items():
            if v is not None and k != time_key:
                bucket[k] = v
    if bucket is not None:
        out.append(bucket)
    return out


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


def _coerce_point(row: Dict[str, Any]) -> Dict[str, Any]:
    """Ensure all values are JSON-serialisable (psycopg3 returns Python native types)."""
    return {k: (float(v) if hasattr(v, "__float__") and not isinstance(v, (int, float, bool)) else v)
            for k, v in row.items()}


def _iso(dt: Any) -> Optional[str]:
    if isinstance(dt, datetime):
        return dt.isoformat()
    return None


def _session_type_name(code: Any) -> str:
    try:
        n = int(code)
    except (TypeError, ValueError):
        return "Unknown"
    return SESSION_TYPE_NAMES.get(n, f"Session type {n}")


def _weather_name(code: Any) -> str:
    try:
        n = int(code)
    except (TypeError, ValueError):
        return "Unknown"
    return WEATHER_NAMES.get(n, f"Code {n}")


def _fetch_weather_timeline(cur: Any, session_uid: int) -> List[Dict[str, Any]]:
    """Distinct weather runs with the lap each change first appeared."""
    cur.execute(
        """
        WITH weather_ordered AS (
            SELECT
                weather,
                session_time,
                LAG(weather) OVER (ORDER BY session_time) AS prev_weather
            FROM session_condition
            WHERE session_uid = %s
        ),
        weather_changes AS (
            SELECT weather, session_time
            FROM weather_ordered
            WHERE prev_weather IS NULL OR weather IS DISTINCT FROM prev_weather
        ),
        lap_starts AS (
            SELECT lap_number, MIN(session_time) AS start_time
            FROM race_state
            WHERE session_uid = %s AND lap_number > 0
            GROUP BY lap_number
        )
        SELECT
            c.weather,
            c.session_time,
            (
                SELECT ls.lap_number
                FROM lap_starts ls
                WHERE ls.start_time <= c.session_time
                ORDER BY ls.start_time DESC
                LIMIT 1
            ) AS lap_from
        FROM weather_changes c
        ORDER BY c.session_time ASC
        """,
        (session_uid, session_uid),
    )
    timeline: List[Dict[str, Any]] = []
    for weather, session_time, lap_from in cur.fetchall():
        timeline.append(
            {
                "weather": int(weather),
                "weather_name": _weather_name(weather),
                "session_time": round(float(session_time), 3) if session_time is not None else 0.0,
                "lap_from": int(lap_from) if lap_from is not None else None,
            }
        )
    return _compact_weather_timeline(timeline)


def _compact_weather_timeline(
    rows: List[Dict[str, Any]],
    min_duration_s: float = 10.0,
) -> List[Dict[str, Any]]:
    """Drop packet flicker (sub-10s states) and merge consecutive identical weather."""
    if len(rows) <= 1:
        return rows
    durable: List[Dict[str, Any]] = []
    for i, row in enumerate(rows):
        is_last = i + 1 >= len(rows)
        nxt = rows[i + 1]["session_time"] if not is_last else None
        duration = float("inf") if is_last else max(0.0, float(nxt) - float(row["session_time"]))
        if duration < min_duration_s:
            continue
        if durable and durable[-1]["weather"] == row["weather"]:
            continue
        durable.append(row)
    return durable


def _track_display_name(track_id: Any, db_name: Any = None) -> str:
    try:
        tid = int(track_id)
    except (TypeError, ValueError):
        return str(db_name).strip() if db_name else "Unknown track"
    if tid < 0:
        return str(db_name).strip() if db_name else "Unknown track"
    named = TRACK_ID_TO_NAME.get(tid)
    if named:
        return named
    if db_name and str(db_name).strip():
        return str(db_name).strip()
    return f"Track {tid}"


def _compound_name(code: Any) -> str:
    try:
        n = int(code)
    except (TypeError, ValueError):
        return "Unknown"
    return TYRE_COMPOUND_NAMES.get(n, f"Compound {n}")


def _rows_to_relative_t(
    rows: List[Dict[str, Any]], time_key: str = "session_time"
) -> Tuple[List[Dict[str, Any]], float]:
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


# ---------------------------------------------------------------------------
# resolve_vehicle_idx
# ---------------------------------------------------------------------------

def resolve_vehicle_idx(session_uid: int, vehicle_idx: int) -> Tuple[int, bool]:
    """
    If vehicle_idx < 0, return the car index with the most driver_input rows
    for this session.  Falls back to race_state if driver_input is empty.
    """
    if vehicle_idx >= 0:
        return vehicle_idx, False

    with get_pool().connection() as conn:
        conn.autocommit = True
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


# ---------------------------------------------------------------------------
# list_sessions
# ---------------------------------------------------------------------------

def list_sessions(limit: int = 50) -> List[Dict[str, Any]]:
    """
    Return sessions ordered by most recently active.
    Always includes the original keys (session_uid, sample_count,
    session_time_start, session_time_end) plus track/date metadata for UI labels.
    """
    with get_pool().connection() as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    s.session_uid,
                    s.first_session_time,
                    s.last_session_time,
                    COALESCE(d.cnt, 0)::bigint AS sample_count,
                    s.track_id,
                    t.name,
                    s.first_seen_at,
                    s.last_seen_at,
                    s.session_type,
                    s.total_laps_configured,
                    s.status
                FROM session s
                LEFT JOIN track t ON t.track_id = s.track_id
                LEFT JOIN (
                    SELECT session_uid, COUNT(*) AS cnt
                    FROM driver_input
                    GROUP BY session_uid
                ) d ON d.session_uid = s.session_uid
                UNION ALL
                -- Telemetry recorded before its session row existed (orphans) stays listable.
                SELECT
                    d.session_uid,
                    d.t0,
                    d.t1,
                    d.cnt,
                    NULL, NULL, NULL,
                    d.last_created,
                    NULL, NULL, NULL
                FROM (
                    SELECT session_uid, COUNT(*) AS cnt,
                           MIN(session_time) AS t0, MAX(session_time) AS t1,
                           MAX(created_at) AS last_created
                    FROM driver_input
                    GROUP BY session_uid
                ) d
                WHERE NOT EXISTS (
                    SELECT 1 FROM session s WHERE s.session_uid = d.session_uid
                )
                ORDER BY 8 DESC NULLS LAST
                LIMIT %s
                """,
                (limit,),
            )
            sessions: List[Dict[str, Any]] = []
            for row in cur.fetchall():
                su, t0, t1, n, track_id, track_db_name, first_seen, last_seen, stype, laps_cfg, status = row
                tid = int(track_id) if track_id is not None else -1
                sessions.append(
                    {
                        "session_uid": session_uid_to_api_str(int(su)),
                        "sample_count": int(n),
                        "session_time_start": float(t0) if t0 is not None else 0.0,
                        "session_time_end": float(t1) if t1 is not None else 0.0,
                        "track_id": tid,
                        "track_name": _track_display_name(tid, track_db_name),
                        "first_seen_at": _iso(first_seen),
                        "last_seen_at": _iso(last_seen),
                        "session_type": int(stype) if stype is not None else 0,
                        "session_type_name": _session_type_name(stype),
                        "total_laps_configured": int(laps_cfg) if laps_cfg is not None else 0,
                        "status": str(status) if status is not None else "active",
                    }
                )
            return sessions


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
    """
    Delete one session and all child telemetry (FK ON DELETE CASCADE).
    Telemetry without a session row (orphans) is deleted table by table.
    Track / driver / team catalog rows are kept.
    Returns None if the session_uid is not stored anywhere.
    """
    with get_pool().connection() as conn:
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
        conn.commit()
    return {
        "ok": True,
        "deleted": samples,
        "session_uid": session_uid_to_api_str(session_uid),
    }


# ---------------------------------------------------------------------------
# get_session_header_meta
# ---------------------------------------------------------------------------

def get_session_header_meta(session_uid: int) -> Dict[str, Any]:
    """
    Session header for the analytics UI.
    Replaces the old single-table query on `session_data` with:
      1. JOIN between `session` and `track`  (static metadata)
      2. Latest row from `session_condition`  (environmental snapshot)
      3. MAX aggregates from `race_state`     (lap / pit counters)
    """
    with get_pool().connection() as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            # ── Query 1: static session + track metadata ──────────────────────
            cur.execute(
                """
                SELECT s.track_id, t.length_m, s.total_laps_configured, s.session_type
                FROM session s
                LEFT JOIN track t ON t.track_id = s.track_id
                WHERE s.session_uid = %s
                """,
                (session_uid,),
            )
            meta_row = cur.fetchone()

            track_id = -1
            track_name = "Unknown"
            track_length = 0
            total_laps_cfg = 0

            if meta_row:
                track_id = int(meta_row[0]) if meta_row[0] is not None else -1
                track_length = int(meta_row[1]) if meta_row[1] is not None else 0
                total_laps_cfg = int(meta_row[2]) if meta_row[2] is not None else 0
                track_name = TRACK_ID_TO_NAME.get(track_id, f"Track {track_id}")

            # ── Query 2: latest environmental snapshot ────────────────────────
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
            cond_row = cur.fetchone()
            weather = int(cond_row[0]) if cond_row else 0
            tr_temp = int(cond_row[1]) if cond_row else 0
            air_temp = int(cond_row[2]) if cond_row else 0
            weather_timeline = _fetch_weather_timeline(cur, session_uid)

            # ── Query 3: race state aggregates ───────────────────────────────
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
        "weather_timeline": weather_timeline,
        "track_temperature_c": tr_temp,
        "air_temperature_c": air_temp,
        "max_lap_number_seen": max_lap,
        "pit_stops_end": pit_stops,
    }


# ---------------------------------------------------------------------------
# _fetch_table_series  (shared by all telemetry time-series endpoints)
# ---------------------------------------------------------------------------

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
    with get_pool().connection() as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {cols_sql} FROM {pg_table} {where} ORDER BY session_time ASC",
                tuple(params),
            )
            raw = cur.fetchall()
    names = ["session_time", *columns]
    rows = _merge_frames([dict(zip(names, r)) for r in raw], names)
    return _downsample(rows, max_points)


# ---------------------------------------------------------------------------
# Public analytics functions
# ---------------------------------------------------------------------------

def get_driver_inputs(
    session_uid: int,
    vehicle_idx: int,
    max_points: int,
    t_min: Optional[float] = None,
    t_max: Optional[float] = None,
) -> Dict[str, Any]:
    cols = (
        "speed", "throttle", "brake", "steer", "clutch",
        "gear", "engine_rpm", "drs", "suggested_gear", "frame_id",
    )
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    rows = _fetch_table_series(session_uid, vid, "driver_input", cols, max_points, t_min, t_max)
    series, t0 = _rows_to_relative_t(rows)
    return {
        "session_uid": session_uid_to_api_str(session_uid),
        "vehicle_idx": vid,
        "vehicle_idx_auto": auto,
        "time_origin_session_time": t0,
        "points": series,
    }


def get_tyre_data(session_uid: int, vehicle_idx: int, max_points: int) -> Dict[str, Any]:
    cols = (
        "tyre_wear_fl", "tyre_wear_fr", "tyre_wear_rl", "tyre_wear_rr",
        "tyre_temp_surface_fl", "tyre_temp_surface_fr", "tyre_temp_surface_rl", "tyre_temp_surface_rr",
        "tyre_temp_inner_fl", "tyre_temp_inner_fr", "tyre_temp_inner_rl", "tyre_temp_inner_rr",
        "tyre_pressure_fl", "tyre_pressure_fr", "tyre_pressure_rl", "tyre_pressure_rr",
        "tyre_age_laps", "tyre_compound_actual", "tyre_compound_visual",
    )
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    rows = _fetch_table_series(session_uid, vid, "tyre_state", cols, max_points)
    series, t0 = _rows_to_relative_t(rows)
    return {
        "session_uid": session_uid_to_api_str(session_uid),
        "vehicle_idx": vid,
        "vehicle_idx_auto": auto,
        "time_origin_session_time": t0,
        "points": series,
    }


def get_strategy_data(session_uid: int, vehicle_idx: int, max_points: int) -> Dict[str, Any]:
    cols = (
        "fuel_in_tank", "fuel_capacity", "fuel_remaining_laps", "fuel_mix",
        "ers_energy", "ers_deploy_mode",
        "ers_harvested_mguk", "ers_harvested_mguh", "ers_deployed_this_lap",
    )
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    rows = _fetch_table_series(session_uid, vid, "strategy_state", cols, max_points)
    series, t0 = _rows_to_relative_t(rows)
    return {
        "session_uid": session_uid_to_api_str(session_uid),
        "vehicle_idx": vid,
        "vehicle_idx_auto": auto,
        "time_origin_session_time": t0,
        "points": series,
    }


def get_race_state(session_uid: int, vehicle_idx: int, max_points: int) -> Dict[str, Any]:
    cols = (
        "lap_number", "lap_distance", "total_distance",
        "current_lap_time", "last_lap_time",
        "sector", "position",
        "delta_to_car_in_front", "delta_to_leader",
        "pit_status", "num_pit_stops",
        "penalties", "warnings",
        "result_status", "driver_status",
    )
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    rows = _fetch_table_series(session_uid, vid, "race_state", cols, max_points)
    series, t0 = _rows_to_relative_t(rows)
    return {
        "session_uid": session_uid_to_api_str(session_uid),
        "vehicle_idx": vid,
        "vehicle_idx_auto": auto,
        "time_origin_session_time": t0,
        "points": series,
    }


def get_car_motion(session_uid: int, vehicle_idx: int, max_points: int) -> Dict[str, Any]:
    cols = (
        "pos_x", "pos_y", "pos_z",
        "vel_x", "vel_y", "vel_z",
        "g_force_lat", "g_force_long", "g_force_vert",
        "yaw", "pitch", "roll",
    )
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    rows = _fetch_table_series(session_uid, vid, "car_motion", cols, max_points)
    series, t0 = _rows_to_relative_t(rows)
    return {
        "session_uid": session_uid_to_api_str(session_uid),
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
    with get_pool().connection() as conn:
        conn.autocommit = True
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
    session_end = float(end) if end is not None else (safety_car[-1][0] if safety_car else 0.0)
    return {
        "session_uid": session_uid_to_api_str(session_uid),
        "vehicle_idx": vid,
        "vehicle_idx_auto": auto,
        **build_race_events(safety_car, events, laps, vid, session_end, sector_flags),
    }


# ---------------------------------------------------------------------------
# compute_summary
# ---------------------------------------------------------------------------

def compute_summary(session_uid: int, vehicle_idx: int) -> Dict[str, Any]:
    """Aggregates for the /session/{id}/summary endpoint."""
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    vehicle_idx = vid

    meta = get_session_header_meta(session_uid)

    with get_pool().connection() as conn:
        conn.autocommit = True
        with conn.cursor() as cur:

            # ── Lap times ────────────────────────────────────────────────────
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

            last_seen: Dict[int, int] = {}
            for last_ms, lap_num, _st in lap_rows:
                ln = int(lap_num)
                lm = int(last_ms)
                if ln > 0 and lm > 0:
                    last_seen[ln] = lm
            lap_times_ms: List[int] = [
                last_seen[k] for k in sorted(last_seen.keys()) if k >= 2
            ]

            best_lap_ms = min(lap_times_ms) if lap_times_ms else None
            avg_lap_ms = int(sum(lap_times_ms) / len(lap_times_ms)) if lap_times_ms else None

            # ── Tyre wear ─────────────────────────────────────────────────────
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

            # ── Fuel ─────────────────────────────────────────────────────────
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

            # ── Pit stops ─────────────────────────────────────────────────────
            cur.execute(
                "SELECT MAX(num_pit_stops) FROM race_state WHERE session_uid = %s AND vehicle_idx = %s",
                (session_uid, vehicle_idx),
            )
            pit_row = cur.fetchone()
            pit_max = int(pit_row[0] or 0) if pit_row and pit_row[0] is not None else 0

            # ── ERS deploy mode breakdown ─────────────────────────────────────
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

    fastest_lap_num: Optional[int] = None
    if lap_times_ms and best_lap_ms:
        for ln, ms in last_seen.items():
            if ms == best_lap_ms:
                fastest_lap_num = ln
                break

    return {
        **meta,
        "session_uid": session_uid_to_api_str(session_uid),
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


# ---------------------------------------------------------------------------
# ML dataset readiness
# ---------------------------------------------------------------------------

def _check(
    check_id: str,
    label: str,
    status: str,
    detail: str,
    relevance: str,
) -> Dict[str, str]:
    return {
        "id": check_id,
        "label": label,
        "status": status,
        "detail": detail,
        "model_relevance": relevance,
    }


def _overall_status(checks: List[Dict[str, str]]) -> str:
    statuses = {c["status"] for c in checks}
    if "fail" in statuses:
        return "fail"
    if "warn" in statuses:
        return "warn"
    return "pass"


def compute_session_ml_readiness(session_uid: int, vehicle_idx: int = -1) -> Dict[str, Any]:
    """
    Score whether a stored session has the channels and coverage needed to
    build lap_feature rows (tyre/fuel/ERS/pit models). Does not prove the
    future model will generalise — only that the telemetry is usable.
    """
    vid, auto = resolve_vehicle_idx(session_uid, vehicle_idx)
    meta = get_session_header_meta(session_uid)

    with get_pool().connection() as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM driver_input
                     WHERE session_uid = %s AND vehicle_idx = %s),
                    (SELECT COUNT(*) FROM tyre_state
                     WHERE session_uid = %s AND vehicle_idx = %s),
                    (SELECT COUNT(*) FROM strategy_state
                     WHERE session_uid = %s AND vehicle_idx = %s),
                    (SELECT COUNT(*) FROM race_state
                     WHERE session_uid = %s AND vehicle_idx = %s),
                    (SELECT COUNT(*) FROM car_motion
                     WHERE session_uid = %s AND vehicle_idx = %s),
                    (SELECT COUNT(*) FROM car_damage
                     WHERE session_uid = %s AND vehicle_idx = %s),
                    (SELECT COUNT(*) FROM session_condition
                     WHERE session_uid = %s)
                """,
                (session_uid, vid) * 6 + (session_uid,),
            )
            counts_row = cur.fetchone() or (0, 0, 0, 0, 0, 0, 0)
            n_driver, n_tyre, n_strategy, n_race, n_motion, n_damage, n_cond = (
                int(x or 0) for x in counts_row
            )

            cur.execute(
                """
                SELECT MIN(session_time), MAX(session_time)
                FROM driver_input
                WHERE session_uid = %s AND vehicle_idx = %s
                """,
                (session_uid, vid),
            )
            tspan = cur.fetchone()
            t_min = float(tspan[0]) if tspan and tspan[0] is not None else None
            t_max = float(tspan[1]) if tspan and tspan[1] is not None else None

            cur.execute(
                """
                SELECT COUNT(DISTINCT lap_number)
                FROM race_state
                WHERE session_uid = %s AND vehicle_idx = %s
                  AND last_lap_time > 500 AND lap_number >= 2
                """,
                (session_uid, vid),
            )
            timed_laps = int((cur.fetchone() or (0,))[0] or 0)

            cur.execute(
                """
                SELECT MAX(lap_number), MAX(num_pit_stops)
                FROM race_state
                WHERE session_uid = %s AND vehicle_idx = %s
                """,
                (session_uid, vid),
            )
            race_mx = cur.fetchone() or (0, 0)
            max_lap = int(race_mx[0] or 0)
            pit_stops = int(race_mx[1] or 0)

            cur.execute(
                """
                SELECT tyre_wear_fl, tyre_wear_fr, tyre_wear_rl, tyre_wear_rr, session_time
                FROM tyre_state
                WHERE session_uid = %s AND vehicle_idx = %s
                  AND tyre_wear_fl IS NOT NULL
                ORDER BY session_time ASC
                LIMIT 1
                """,
                (session_uid, vid),
            )
            wear_first = cur.fetchone()
            cur.execute(
                """
                SELECT tyre_wear_fl, tyre_wear_fr, tyre_wear_rl, tyre_wear_rr, session_time
                FROM tyre_state
                WHERE session_uid = %s AND vehicle_idx = %s
                  AND tyre_wear_fl IS NOT NULL
                ORDER BY session_time DESC
                LIMIT 1
                """,
                (session_uid, vid),
            )
            wear_last = cur.fetchone()

            cur.execute(
                """
                SELECT MAX(tyre_age_laps),
                       ARRAY_AGG(DISTINCT tyre_compound_actual)
                           FILTER (WHERE tyre_compound_actual IS NOT NULL)
                FROM tyre_state
                WHERE session_uid = %s AND vehicle_idx = %s
                """,
                (session_uid, vid),
            )
            tyre_extra = cur.fetchone() or (None, None)
            max_tyre_age = int(tyre_extra[0]) if tyre_extra[0] is not None else 0
            raw_compounds = tyre_extra[1]
            compound_ids: List[int] = []
            if raw_compounds:
                try:
                    compound_ids = [int(x) for x in list(raw_compounds) if x is not None]
                except (TypeError, ValueError):
                    compound_ids = []

            cur.execute(
                """
                SELECT fuel_in_tank FROM strategy_state
                WHERE session_uid = %s AND vehicle_idx = %s
                ORDER BY session_time ASC LIMIT 1
                """,
                (session_uid, vid),
            )
            fuel_first_row = cur.fetchone()
            cur.execute(
                """
                SELECT fuel_in_tank FROM strategy_state
                WHERE session_uid = %s AND vehicle_idx = %s
                ORDER BY session_time DESC LIMIT 1
                """,
                (session_uid, vid),
            )
            fuel_last_row = cur.fetchone()

            cur.execute(
                """
                SELECT MIN(ers_energy), MAX(ers_energy), COUNT(DISTINCT ers_deploy_mode)
                FROM strategy_state
                WHERE session_uid = %s AND vehicle_idx = %s
                """,
                (session_uid, vid),
            )
            ers_row = cur.fetchone() or (None, None, 0)

            cur.execute(
                """
                SELECT first_seen_at, session_type, status
                FROM session WHERE session_uid = %s
                """,
                (session_uid,),
            )
            sess_row = cur.fetchone()

    duration_s = (t_max - t_min) if t_min is not None and t_max is not None else 0.0
    hz = ((n_driver - 1) / duration_s) if duration_s > 1.0 and n_driver > 1 else 0.0

    def _avg4(row: Any) -> Optional[float]:
        if not row:
            return None
        vals = [float(row[i] or 0) for i in range(4)]
        return sum(vals) / 4.0

    wear_start = _avg4(wear_first)
    wear_end = _avg4(wear_last)
    wear_delta = (
        round(wear_end - wear_start, 3)
        if wear_start is not None and wear_end is not None
        else None
    )
    fuel_start = float(fuel_first_row[0]) if fuel_first_row and fuel_first_row[0] is not None else None
    fuel_end = float(fuel_last_row[0]) if fuel_last_row and fuel_last_row[0] is not None else None
    fuel_delta = (
        round(fuel_start - fuel_end, 3)
        if fuel_start is not None and fuel_end is not None
        else None
    )
    ers_min = float(ers_row[0]) if ers_row[0] is not None else None
    ers_max = float(ers_row[1]) if ers_row[1] is not None else None
    ers_modes = int(ers_row[2] or 0)
    laps_cfg = int(meta.get("total_laps_configured") or 0)

    checks: List[Dict[str, str]] = []

    def channel(name: str, n: int, required: bool, relevance: str) -> None:
        if n > 0:
            status, detail = "pass", f"{n:,} rows"
        elif required:
            status, detail = "fail", "No rows — this channel is required for lap features"
        else:
            status, detail = "warn", "No rows"
        checks.append(_check(name, name.replace("_", " ").title(), status, detail, relevance))

    channel("driver_input", n_driver, True, "Throttle, brake, steer, speed, DRS")
    channel("tyre_state", n_tyre, True, "Wear, temperature, compound, tyre age")
    channel("strategy_state", n_strategy, True, "Fuel load and ERS energy")
    channel("race_state", n_race, True, "Lap times, position, pit status")
    channel("car_motion", n_motion, True, "G-forces, trajectory, braking peaks")
    channel("car_damage", n_damage, False, "Damage deltas per lap")
    channel("session_condition", n_cond, False, "Weather and track/air temperature")

    if n_driver == 0 or duration_s < 5:
        checks.append(_check(
            "sample_rate", "Sample rate",
            "fail" if n_driver == 0 else "warn",
            "Session too short to estimate Hz" if n_driver else "No driver_input samples",
            "Tick resolution for steering RMS and G-peaks",
        ))
    elif hz >= 8:
        checks.append(_check(
            "sample_rate", "Sample rate", "pass",
            f"~{hz:.1f} Hz over {duration_s / 60:.1f} min",
            "Tick resolution for steering RMS and G-peaks",
        ))
    elif hz >= 2:
        checks.append(_check(
            "sample_rate", "Sample rate", "warn",
            f"~{hz:.1f} Hz — usable but coarse (WRITE_EVERY_N or packet loss?)",
            "Tick resolution for steering RMS and G-peaks",
        ))
    else:
        checks.append(_check(
            "sample_rate", "Sample rate", "fail",
            f"~{hz:.1f} Hz — too sparse for lap_feature dynamics",
            "Tick resolution for steering RMS and G-peaks",
        ))

    if timed_laps >= 15:
        lap_status, lap_detail = "pass", f"{timed_laps} timed laps"
    elif timed_laps >= 5:
        lap_status, lap_detail = "warn", f"{timed_laps} timed laps — enough to inspect, thin for training"
    else:
        lap_status, lap_detail = "fail", f"{timed_laps} timed laps — need several completed laps"
    if laps_cfg > 0:
        lap_detail += f" (configured {laps_cfg})"
        if max_lap < max(1, int(0.5 * laps_cfg)) and timed_laps < 15:
            if lap_status == "pass":
                lap_status = "warn"
            lap_detail += f" · farthest lap seen: {max_lap}"
    checks.append(_check(
        "timed_laps", "Completed laps", lap_status, lap_detail,
        "Training grain is one row per lap (lap_feature)",
    ))

    if wear_delta is None:
        checks.append(_check(
            "tyre_wear", "Tyre wear change", "fail",
            "No wear samples — cannot label degradation",
            "Tyre degradation model",
        ))
    elif wear_delta >= 0.2:
        checks.append(_check(
            "tyre_wear", "Tyre wear change", "pass",
            f"Average wear {wear_start:.2f}% → {wear_end:.2f}% (Δ {wear_delta:.2f})",
            "Tyre degradation model",
        ))
    else:
        checks.append(_check(
            "tyre_wear", "Tyre wear change", "warn",
            f"Wear barely moved (Δ {wear_delta:.2f}%) — short stint or wear setting off",
            "Tyre degradation model",
        ))

    if fuel_delta is None:
        checks.append(_check(
            "fuel", "Fuel consumption", "fail",
            "No fuel samples",
            "Fuel-per-lap and FUEL_DELTA recommendations",
        ))
    elif fuel_delta >= 0.3:
        checks.append(_check(
            "fuel", "Fuel consumption", "pass",
            f"{fuel_start:.2f} kg → {fuel_end:.2f} kg (used {fuel_delta:.2f} kg)",
            "Fuel-per-lap and FUEL_DELTA recommendations",
        ))
    else:
        checks.append(_check(
            "fuel", "Fuel consumption", "warn",
            f"Fuel barely dropped (used {fuel_delta:.2f} kg) — practice/short run or fuel usage off",
            "Fuel-per-lap and FUEL_DELTA recommendations",
        ))

    ers_span = (ers_max - ers_min) if ers_min is not None and ers_max is not None else 0.0
    if n_strategy == 0:
        checks.append(_check(
            "ers", "ERS activity", "fail", "No strategy_state rows",
            "ERS harvest/deploy features",
        ))
    elif ers_modes > 1 or ers_span > 1000:
        checks.append(_check(
            "ers", "ERS activity", "pass",
            f"{ers_modes} deploy mode(s) · energy range {ers_span:.0f} J",
            "ERS harvest/deploy features",
        ))
    else:
        checks.append(_check(
            "ers", "ERS activity", "warn",
            "ERS looked static — still usable if you did not change modes",
            "ERS harvest/deploy features",
        ))

    if pit_stops > 0 or max_tyre_age >= 12:
        checks.append(_check(
            "stint", "Stint / pit coverage", "pass",
            f"{pit_stops} pit stop(s) · max tyre age {max_tyre_age} laps",
            "PIT_WINDOW, TYRE_CHANGE, compound choice",
        ))
    elif max_tyre_age >= 5 or timed_laps >= 8:
        checks.append(_check(
            "stint", "Stint / pit coverage", "warn",
            f"{pit_stops} pit stop(s) · max tyre age {max_tyre_age} laps — weak for strategy, OK for per-lap wear",
            "PIT_WINDOW, TYRE_CHANGE, compound choice",
        ))
    else:
        checks.append(_check(
            "stint", "Stint / pit coverage", "warn",
            f"No pits and short tyre age ({max_tyre_age} laps) — skip this session for strategy models",
            "PIT_WINDOW, TYRE_CHANGE, compound choice",
        ))

    overall = _overall_status(checks)
    headlines = {
        "pass": "Ready for lap-level training",
        "warn": "Usable, with gaps - some models will be weak",
        "fail": "Not ready - missing required telemetry or too few laps",
    }

    first_seen = _iso(sess_row[0]) if sess_row else None
    session_type = int(sess_row[1]) if sess_row and sess_row[1] is not None else 0

    return {
        "session_uid": session_uid_to_api_str(session_uid),
        "vehicle_idx": vid,
        "vehicle_idx_auto": auto,
        "overall": overall,
        "headline": headlines[overall],
        "track_name": meta.get("track_name") or "Unknown track",
        "track_id": meta.get("track_id"),
        "session_type": session_type,
        "session_type_name": _session_type_name(session_type),
        "first_seen_at": first_seen,
        "status": str(sess_row[2]) if sess_row and sess_row[2] is not None else None,
        "metrics": {
            "duration_s": round(duration_s, 1),
            "driver_input_rows": n_driver,
            "sample_hz": round(hz, 2),
            "timed_laps": timed_laps,
            "max_lap_seen": max_lap,
            "total_laps_configured": laps_cfg,
            "pit_stops": pit_stops,
            "max_tyre_age_laps": max_tyre_age,
            "compounds": [_compound_name(c) for c in compound_ids],
            "wear_start_pct": round(wear_start, 3) if wear_start is not None else None,
            "wear_end_pct": round(wear_end, 3) if wear_end is not None else None,
            "wear_delta_pct": wear_delta,
            "fuel_start_kg": round(fuel_start, 3) if fuel_start is not None else None,
            "fuel_end_kg": round(fuel_end, 3) if fuel_end is not None else None,
            "fuel_used_kg": fuel_delta,
            "weather": meta.get("weather"),
            "weather_timeline": meta.get("weather_timeline") or [],
            "track_temperature_c": meta.get("track_temperature_c"),
            "air_temperature_c": meta.get("air_temperature_c"),
        },
        "checks": checks,
    }


def compute_corpus_ml_readiness(limit: int = 100) -> Dict[str, Any]:
    """Coverage across stored sessions: tracks, laps, compounds, weather, pits."""
    sessions = list_sessions(limit=limit)

    with get_pool().connection() as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM session")
            session_count = int((cur.fetchone() or (0,))[0] or 0)

            cur.execute(
                """
                SELECT COUNT(DISTINCT track_id)
                FROM session
                WHERE track_id IS NOT NULL
                """
            )
            track_count = int((cur.fetchone() or (0,))[0] or 0)

            cur.execute(
                """
                SELECT t.track_id, t.name, COUNT(*) AS n
                FROM session s
                LEFT JOIN track t ON t.track_id = s.track_id
                WHERE s.track_id IS NOT NULL
                GROUP BY t.track_id, t.name
                ORDER BY n DESC, t.track_id
                """
            )
            tracks = [
                {
                    "track_id": int(r[0]) if r[0] is not None else -1,
                    "track_name": _track_display_name(r[0], r[1]),
                    "session_count": int(r[2] or 0),
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                """
                SELECT COUNT(*) FROM (
                    SELECT session_uid, vehicle_idx, lap_number
                    FROM race_state
                    WHERE last_lap_time > 500 AND lap_number >= 2
                    GROUP BY session_uid, vehicle_idx, lap_number
                ) laps
                """
            )
            timed_laps = int((cur.fetchone() or (0,))[0] or 0)

            cur.execute(
                """
                SELECT COUNT(DISTINCT tyre_compound_actual)
                FROM tyre_state
                WHERE tyre_compound_actual IS NOT NULL
                """
            )
            compound_count = int((cur.fetchone() or (0,))[0] or 0)

            cur.execute(
                """
                SELECT COUNT(DISTINCT weather) FROM session_condition
                """
            )
            weather_count = int((cur.fetchone() or (0,))[0] or 0)

            cur.execute(
                """
                SELECT COUNT(DISTINCT session_uid)
                FROM race_state
                WHERE num_pit_stops > 0
                """
            )
            sessions_with_pits = int((cur.fetchone() or (0,))[0] or 0)

    target_tracks = 24
    if track_count >= target_tracks:
        tracks_status = "pass"
        tracks_detail = f"{track_count} distinct tracks (target {target_tracks})"
    elif track_count >= 1:
        tracks_status = "warn"
        tracks_detail = f"{track_count} / {target_tracks} tracks — keep collecting"
    else:
        tracks_status = "fail"
        tracks_detail = "No tracks stored yet"

    if timed_laps >= 400:
        laps_status, laps_detail = "pass", f"{timed_laps:,} timed laps in the database"
    elif timed_laps >= 50:
        laps_status, laps_detail = "warn", f"{timed_laps:,} timed laps — enough to prototype, thin for 24-track models"
    else:
        laps_status, laps_detail = "fail", f"{timed_laps:,} timed laps — need more completed laps"

    if compound_count >= 2:
        compounds_status, compounds_detail = "pass", f"{compound_count} compounds seen"
    elif compound_count == 1:
        compounds_status, compounds_detail = "warn", "Only one compound — compound-choice models cannot learn"
    else:
        compounds_status, compounds_detail = "fail", "No compound data"

    if weather_count >= 2:
        weather_status, weather_detail = "pass", f"{weather_count} weather codes"
    else:
        weather_status, weather_detail = "warn", "Single weather so far — dry-only corpus is OK, not diverse"

    if sessions_with_pits >= 3:
        pit_status, pit_detail = "pass", f"{sessions_with_pits} sessions include a pit stop"
    elif sessions_with_pits >= 1:
        pit_status, pit_detail = "warn", f"{sessions_with_pits} session(s) with a pit — strategy labels are scarce"
    else:
        pit_status, pit_detail = "warn", "No pit stops stored — skip PIT_WINDOW until a race actually pits"

    checks = [
        _check("tracks", "Track coverage", tracks_status, tracks_detail, "Generalisation across circuits"),
        _check("laps", "Timed laps in corpus", laps_status, laps_detail, "Sample count for lap_feature"),
        _check("compounds", "Tyre compounds", compounds_status, compounds_detail, "COMPOUND_CHOICE / degradation by compound"),
        _check("weather", "Weather mix", weather_status, weather_detail, "Environmental features"),
        _check("pits", "Pit-stop sessions", pit_status, pit_detail, "PIT_WINDOW / TYRE_CHANGE"),
    ]
    overall = _overall_status(checks)
    headlines = {
        "pass": "Corpus looks sufficient to start training",
        "warn": "Corpus is growing - usable, but coverage is still thin",
        "fail": "Not enough stored racing yet",
    }

    return {
        "overall": overall,
        "headline": headlines[overall],
        "session_count": session_count,
        "track_count": track_count,
        "target_tracks": target_tracks,
        "timed_laps": timed_laps,
        "sessions_with_pits": sessions_with_pits,
        "tracks": tracks,
        "checks": checks,
        "sessions": sessions,
    }
