"""Timescale/Postgres writer for live UDP (mirror of mysql_sink, PHASE schema names).

UDP thread enqueues parsed packets; a worker upserts ``session`` /
``session_participant`` then INSERTs hypertables. Live Race Engineer polls
those tables for completed-lap Decision Engine runs.

Does not change the UDP parser, TelemetryState, lap/feature builders, or
Decision Engine policies.

Other cars go to the separate opponent_* tables (telemetry.opponent_telemetry), in
their own transaction after the player rows: an opponent write can never roll back or
delay a player write, and the player tables never receive another car.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
from typing import Any, Dict, Iterable, List, Optional, Tuple

from telemetry.lap_builder import load_pg_kwargs
from telemetry.mysql_sink import parsed_to_db_rows
from telemetry.opponent_telemetry import (
    OPPONENT_SCHEMA_FILE,
    OPPONENT_TABLES,
    REWIND_CLEAR_SQL,
    REWIND_DELETE_SQL,
    OpponentTracker,
    PendingKey,
    full_row,
    merge_pending,
    opponent_tables_present,
    rewind_pending,
    upsert_sql,
)
from telemetry.parser import TRACK_ID_TO_NAME, session_uid_to_api_str

_SKIP = object()
_INT64_MAX = 2**63
_INT32_MAX = 2**31

logger = logging.getLogger("telemetry.pg")

_HIGH_RATE_TABLES = frozenset(
    {
        "driver_input",
        "tyre_state",
        "strategy_state",
        "race_state",
        "car_motion",
        "car_damage",
    }
)

_MYSQL_TO_PG = {
    "driver_inputs": "driver_input",
    "tyre_data": "tyre_state",
    "strategy_data": "strategy_state",
    "race_state": "race_state",
    "car_motion": "car_motion",
    "session_data": "session_condition",
    "events": "session_event",
    "car_damage": "car_damage",
    "participants": "session_participant",
}

_DRIVER_INPUT_COLS = (
    "session_uid",
    "session_time",
    "frame_id",
    "vehicle_idx",
    "speed",
    "throttle",
    "brake",
    "steer",
    "clutch",
    "gear",
    "engine_rpm",
    "drs",
    "suggested_gear",
)
_TYRE_STATE_COLS = (
    "session_uid",
    "session_time",
    "frame_id",
    "vehicle_idx",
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
_STRATEGY_STATE_COLS = (
    "session_uid",
    "session_time",
    "frame_id",
    "vehicle_idx",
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
_RACE_STATE_COLS = (
    "session_uid",
    "session_time",
    "frame_id",
    "vehicle_idx",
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
    "current_lap_invalid",
    "sector1_time_ms",
    "sector2_time_ms",
)
# database/10_pit_tyre_sets.sql; written only when the live schema has them.
_RACE_STATE_PIT_COLS = (
    "pit_lane_timer_active",
    "pit_lane_time_ms",
    "pit_stop_timer_ms",
    "pit_stop_should_serve_pen",
    "unserved_drive_through_pens",
    "unserved_stop_go_pens",
)
_RACE_STATE_COLS = _RACE_STATE_COLS + _RACE_STATE_PIT_COLS
_CAR_MOTION_COLS = (
    "session_uid",
    "session_time",
    "frame_id",
    "vehicle_idx",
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
_CAR_DAMAGE_COLS = (
    "session_uid",
    "session_time",
    "frame_id",
    "vehicle_idx",
    "tyre_damage_fl",
    "tyre_damage_fr",
    "tyre_damage_rl",
    "tyre_damage_rr",
    "front_wing_damage",
    "rear_wing_damage",
    "floor_damage",
    "diffuser_damage",
    "sidepod_damage",
    "engine_damage",
    "gearbox_damage",
)
_SESSION_CONDITION_COLS = (
    "session_uid",
    "session_time",
    "frame_id",
    "weather",
    "track_temperature",
    "air_temperature",
    "session_time_left",
    "session_duration",
    "safety_car_status",
    "sector1_flag",
    "sector2_flag",
    "sector3_flag",
    "marshal_zones",
)
_SESSION_PIT_COLS = (
    "pit_speed_limit_kph",
    "pit_window_ideal_lap",
    "pit_window_latest_lap",
    "pit_rejoin_position",
)
_SESSION_CONDITION_COLS = _SESSION_CONDITION_COLS + _SESSION_PIT_COLS
_TYRE_SET_COLS = (
    "session_uid",
    "vehicle_idx",
    "session_time",
    "frame_id",
    "set_idx",
    "actual_compound",
    "visual_compound",
    "wear_pct",
    "available",
    "recommended_session",
    "life_span_laps",
    "usable_life_laps",
    "lap_delta_ms",
    "fitted",
    "fitted_idx",
)
_SESSION_EVENT_COLS = (
    "session_uid",
    "vehicle_idx",
    "other_vehicle_idx",
    "session_time",
    "frame_id",
    "lap_number",
    "event_type",
    "event_details",
)

_NOTNULL_ZERO = {
    "driver_input": (
        "speed",
        "throttle",
        "brake",
        "steer",
        "clutch",
        "gear",
        "engine_rpm",
        "drs",
        "suggested_gear",
        "session_time",
        "frame_id",
        "vehicle_idx",
    ),
    "strategy_state": (
        "fuel_in_tank",
        "fuel_capacity",
        "fuel_remaining_laps",
        "fuel_mix",
        "ers_energy",
        "ers_deploy_mode",
        "ers_harvested_mguk",
        "ers_harvested_mguh",
        "ers_deployed_this_lap",
        "session_time",
        "frame_id",
        "vehicle_idx",
    ),
    "race_state": (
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
        "session_time",
        "frame_id",
        "vehicle_idx",
    ),
    "car_motion": (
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
        "session_time",
        "frame_id",
        "vehicle_idx",
    ),
    "car_damage": (
        "tyre_damage_fl",
        "tyre_damage_fr",
        "tyre_damage_rl",
        "tyre_damage_rr",
        "front_wing_damage",
        "rear_wing_damage",
        "floor_damage",
        "diffuser_damage",
        "sidepod_damage",
        "engine_damage",
        "gearbox_damage",
        "session_time",
        "frame_id",
        "vehicle_idx",
    ),
    "session_condition": (
        "weather",
        "track_temperature",
        "air_temperature",
        "session_time_left",
        "session_duration",
        "safety_car_status",
        "sector1_flag",
        "sector2_flag",
        "sector3_flag",
        "session_time",
        "frame_id",
    ),
}

_CASTS = {"marshal_zones": "::jsonb", "event_details": "::jsonb"}


def _insert_sql(table: str, cols: Iterable[str]) -> str:
    cols = list(cols)
    values = ", ".join(f"%({c})s{_CASTS.get(c, '')}" for c in cols)
    return f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({values})"


_INSERT_SQL = {
    "driver_input": (
        "INSERT INTO driver_input (session_uid, session_time, frame_id, vehicle_idx, speed, throttle, "
        "brake, steer, clutch, gear, engine_rpm, drs, suggested_gear) VALUES "
        "(%(session_uid)s, %(session_time)s, %(frame_id)s, %(vehicle_idx)s, %(speed)s, %(throttle)s, "
        "%(brake)s, %(steer)s, %(clutch)s, %(gear)s, %(engine_rpm)s, %(drs)s, %(suggested_gear)s)"
    ),
    "tyre_state": (
        "INSERT INTO tyre_state (session_uid, session_time, frame_id, vehicle_idx, tyre_wear_fl, tyre_wear_fr, "
        "tyre_wear_rl, tyre_wear_rr, tyre_temp_surface_fl, tyre_temp_surface_fr, tyre_temp_surface_rl, "
        "tyre_temp_surface_rr, tyre_temp_inner_fl, tyre_temp_inner_fr, tyre_temp_inner_rl, tyre_temp_inner_rr, "
        "tyre_pressure_fl, tyre_pressure_fr, tyre_pressure_rl, tyre_pressure_rr, tyre_age_laps, "
        "tyre_compound_actual, tyre_compound_visual) VALUES "
        "(%(session_uid)s, %(session_time)s, %(frame_id)s, %(vehicle_idx)s, %(tyre_wear_fl)s, %(tyre_wear_fr)s, "
        "%(tyre_wear_rl)s, %(tyre_wear_rr)s, %(tyre_temp_surface_fl)s, %(tyre_temp_surface_fr)s, "
        "%(tyre_temp_surface_rl)s, %(tyre_temp_surface_rr)s, %(tyre_temp_inner_fl)s, %(tyre_temp_inner_fr)s, "
        "%(tyre_temp_inner_rl)s, %(tyre_temp_inner_rr)s, %(tyre_pressure_fl)s, %(tyre_pressure_fr)s, "
        "%(tyre_pressure_rl)s, %(tyre_pressure_rr)s, %(tyre_age_laps)s, %(tyre_compound_actual)s, "
        "%(tyre_compound_visual)s)"
    ),
    "strategy_state": (
        "INSERT INTO strategy_state (session_uid, session_time, frame_id, vehicle_idx, fuel_in_tank, fuel_capacity, "
        "fuel_remaining_laps, fuel_mix, ers_energy, ers_deploy_mode, ers_harvested_mguk, ers_harvested_mguh, "
        "ers_deployed_this_lap) VALUES (%(session_uid)s, %(session_time)s, %(frame_id)s, %(vehicle_idx)s, "
        "%(fuel_in_tank)s, %(fuel_capacity)s, %(fuel_remaining_laps)s, %(fuel_mix)s, %(ers_energy)s, "
        "%(ers_deploy_mode)s, %(ers_harvested_mguk)s, %(ers_harvested_mguh)s, %(ers_deployed_this_lap)s)"
    ),
    "race_state": _insert_sql("race_state", _RACE_STATE_COLS),
    "car_motion": (
        "INSERT INTO car_motion (session_uid, session_time, frame_id, vehicle_idx, pos_x, pos_y, pos_z, vel_x, vel_y, "
        "vel_z, g_force_lat, g_force_long, g_force_vert, yaw, pitch, roll) VALUES (%(session_uid)s, %(session_time)s, "
        "%(frame_id)s, %(vehicle_idx)s, %(pos_x)s, %(pos_y)s, %(pos_z)s, %(vel_x)s, %(vel_y)s, %(vel_z)s, "
        "%(g_force_lat)s, %(g_force_long)s, %(g_force_vert)s, %(yaw)s, %(pitch)s, %(roll)s)"
    ),
    "session_condition": _insert_sql("session_condition", _SESSION_CONDITION_COLS),
    "tyre_set": _insert_sql("tyre_set", _TYRE_SET_COLS),
    "session_event": (
        "INSERT INTO session_event (session_uid, vehicle_idx, other_vehicle_idx, session_time, frame_id, "
        "lap_number, event_type, event_details) VALUES (%(session_uid)s, %(vehicle_idx)s, %(other_vehicle_idx)s, "
        "%(session_time)s, %(frame_id)s, %(lap_number)s, %(event_type)s, %(event_details)s::jsonb)"
    ),
    "car_damage": (
        "INSERT INTO car_damage (session_uid, session_time, frame_id, vehicle_idx, tyre_damage_fl, tyre_damage_fr, "
        "tyre_damage_rl, tyre_damage_rr, front_wing_damage, rear_wing_damage, floor_damage, diffuser_damage, "
        "sidepod_damage, engine_damage, gearbox_damage) VALUES (%(session_uid)s, %(session_time)s, %(frame_id)s, "
        "%(vehicle_idx)s, %(tyre_damage_fl)s, %(tyre_damage_fr)s, %(tyre_damage_rl)s, %(tyre_damage_rr)s, "
        "%(front_wing_damage)s, %(rear_wing_damage)s, %(floor_damage)s, %(diffuser_damage)s, %(sidepod_damage)s, "
        "%(engine_damage)s, %(gearbox_damage)s)"
    ),
}

# The track catalog is filled on first appearance; the session upsert drops a track_id it cannot reference.
_ENSURE_TRACK_SQL = """
INSERT INTO track (track_id, name, slug) VALUES (%(track_id)s, %(name)s, %(slug)s)
ON CONFLICT DO NOTHING
"""


def _track_row(track_id: Any) -> Optional[Dict[str, Any]]:
    try:
        tid = int(track_id)
    except (TypeError, ValueError):
        return None
    name = TRACK_ID_TO_NAME.get(tid)
    if not name:
        return None
    slug = name.lower().replace("(", "").replace(")", "").replace(" ", "_")
    return {"track_id": tid, "name": name, "slug": slug}


_UPSERT_TRACK_SQL = """
INSERT INTO track (track_id, name, slug, length_m)
VALUES (%(track_id)s, %(name)s, %(slug)s, %(length_m)s)
ON CONFLICT (track_id) DO UPDATE SET
    length_m = COALESCE(EXCLUDED.length_m, track.length_m)
"""

# driver_id / team_id come from the participants packet; ids outside SMALLINT
# (65535 = human/network player) are dropped before they reach these upserts.
_UPSERT_DRIVER_SQL = """
INSERT INTO driver (driver_id, name, nationality)
VALUES (%(driver_id)s, %(name)s, %(nationality)s)
ON CONFLICT (driver_id) DO UPDATE SET
    name        = EXCLUDED.name,
    nationality = EXCLUDED.nationality
"""

_UPSERT_TEAM_SQL = """
INSERT INTO team (team_id, name)
VALUES (%(team_id)s, NULL)
ON CONFLICT (team_id) DO NOTHING
"""

# Per-lap in-race setup levers (MFD brake bias / diff / wings). COALESCE keeps
# values from earlier packets in the same lap when a later packet lacks them.
_UPSERT_SETUP_ADJUST_SQL = """
INSERT INTO setup_adjust
    (session_uid, vehicle_idx, lap_number, session_time,
     brake_bias, on_throttle_diff, front_wing, next_front_wing,
     off_throttle_diff, rear_wing, created_at, last_updated_at)
VALUES (%(session_uid)s, %(vehicle_idx)s, %(lap_number)s, %(session_time)s,
        %(brake_bias)s, %(on_throttle_diff)s, %(front_wing)s, %(next_front_wing)s,
        %(off_throttle_diff)s, %(rear_wing)s, now(), now())
ON CONFLICT (session_uid, vehicle_idx, lap_number) DO UPDATE SET
    session_time        = EXCLUDED.session_time,
    brake_bias          = COALESCE(EXCLUDED.brake_bias, setup_adjust.brake_bias),
    on_throttle_diff    = COALESCE(EXCLUDED.on_throttle_diff, setup_adjust.on_throttle_diff),
    front_wing          = COALESCE(EXCLUDED.front_wing, setup_adjust.front_wing),
    next_front_wing     = COALESCE(EXCLUDED.next_front_wing, setup_adjust.next_front_wing),
    off_throttle_diff   = COALESCE(EXCLUDED.off_throttle_diff, setup_adjust.off_throttle_diff),
    rear_wing           = COALESCE(EXCLUDED.rear_wing, setup_adjust.rear_wing),
    last_updated_at     = now()
"""

_SMALLINT_MAX = 32767
# Rows upserted in _flush (keyed / catalog), not bulk-INSERTed like the hypertables.
_UPSERT_TABLES = ("session_participant", "car_setup", "driver", "team", "setup_adjust")

_UPSERT_SESSION_SQL = """
INSERT INTO session (
    session_uid, track_id, session_type, total_laps_configured,
    primary_vehicle_idx, first_session_time, last_session_time, last_seen_at,
    game_version, sector2_start_m, sector3_start_m
) VALUES (
    %(session_uid)s,
    CASE
        WHEN %(track_id)s::smallint IS NOT NULL AND EXISTS (
            SELECT 1 FROM track t WHERE t.track_id = %(track_id)s::smallint
        ) THEN %(track_id)s::smallint
        ELSE NULL
    END,
    %(session_type)s,
    %(total_laps_configured)s,
    %(primary_vehicle_idx)s,
    %(session_time)s,
    %(session_time)s,
    now(),
    %(game_version)s,
    %(sector2_start_m)s,
    %(sector3_start_m)s
)
ON CONFLICT (session_uid) DO UPDATE SET
    last_seen_at = now(),
    game_version = COALESCE(EXCLUDED.game_version, session.game_version),
    sector2_start_m = COALESCE(EXCLUDED.sector2_start_m, session.sector2_start_m),
    sector3_start_m = COALESCE(EXCLUDED.sector3_start_m, session.sector3_start_m),
    last_session_time = COALESCE(EXCLUDED.last_session_time, session.last_session_time),
    first_session_time = COALESCE(session.first_session_time, EXCLUDED.first_session_time),
    track_id = COALESCE(EXCLUDED.track_id, session.track_id),
    session_type = COALESCE(EXCLUDED.session_type, session.session_type),
    total_laps_configured = COALESCE(EXCLUDED.total_laps_configured, session.total_laps_configured),
    primary_vehicle_idx = COALESCE(EXCLUDED.primary_vehicle_idx, session.primary_vehicle_idx)
"""

_UPSERT_PARTICIPANT_SQL = """
INSERT INTO session_participant (
    session_uid, vehicle_idx, driver_id, team_id, race_number,
    display_name, ai_controlled, last_updated_at
) VALUES (
    %(session_uid)s, %(vehicle_idx)s, %(driver_id)s, %(team_id)s, %(race_number)s,
    %(display_name)s, %(ai_controlled)s, now()
)
ON CONFLICT (session_uid, vehicle_idx) DO UPDATE SET
    driver_id = COALESCE(EXCLUDED.driver_id, session_participant.driver_id),
    team_id = COALESCE(EXCLUDED.team_id, session_participant.team_id),
    race_number = COALESCE(EXCLUDED.race_number, session_participant.race_number),
    display_name = CASE
        WHEN EXCLUDED.display_name IS NOT NULL
         AND length(trim(EXCLUDED.display_name)) > 0
         AND EXCLUDED.display_name <> 'Player'
        THEN EXCLUDED.display_name
        ELSE COALESCE(session_participant.display_name, EXCLUDED.display_name)
    END,
    last_updated_at = now()
"""

_CAR_SETUP_COLS = (
    "front_wing",
    "rear_wing",
    "on_throttle_diff",
    "off_throttle_diff",
    "front_camber",
    "rear_camber",
    "front_toe",
    "rear_toe",
    "front_suspension",
    "rear_suspension",
    "front_anti_roll_bar",
    "rear_anti_roll_bar",
    "front_ride_height",
    "rear_ride_height",
    "brake_pressure",
    "brake_bias",
    "engine_braking",
    "tyre_pressure_fl",
    "tyre_pressure_fr",
    "tyre_pressure_rl",
    "tyre_pressure_rr",
    "ballast",
    "fuel_load",
)

_UPSERT_CAR_SETUP_SQL = (
    "INSERT INTO car_setup (session_uid, vehicle_idx, "
    + ", ".join(_CAR_SETUP_COLS)
    + ", last_updated_at) VALUES (%(session_uid)s, %(vehicle_idx)s, "
    + ", ".join(f"%({c})s" for c in _CAR_SETUP_COLS)
    + ", now()) ON CONFLICT (session_uid, vehicle_idx) DO UPDATE SET "
    + ", ".join(f"{c} = EXCLUDED.{c}" for c in _CAR_SETUP_COLS)
    + ", last_updated_at = now()"
)

# Rows from the rewound part of the timeline. session_time goes back on flashback,
# so everything recorded after the flashback target is no longer what happened.
# Flashback events themselves stay in session_event: they record that the race was rewound.
_FLASHBACK_TABLES = (
    "driver_input",
    "tyre_state",
    "strategy_state",
    "race_state",
    "car_motion",
    "car_damage",
    "session_condition",
    "session_event",
    "tyre_set",
)

# Columns / tables added after the initial schema. A database without them keeps
# working: the INSERT leaves them out and tyre_set rows are dropped.
_OPTIONAL_COLS = {
    "race_state": _RACE_STATE_PIT_COLS,
    "session_condition": _SESSION_PIT_COLS,
    "tyre_set": _TYRE_SET_COLS,
}

_TABLE_COLS = {
    "driver_input": _DRIVER_INPUT_COLS,
    "tyre_state": _TYRE_STATE_COLS,
    "strategy_state": _STRATEGY_STATE_COLS,
    "race_state": _RACE_STATE_COLS,
    "car_motion": _CAR_MOTION_COLS,
    "car_damage": _CAR_DAMAGE_COLS,
    "session_condition": _SESSION_CONDITION_COLS,
    "session_event": _SESSION_EVENT_COLS,
    "tyre_set": _TYRE_SET_COLS,
}


def insert_sql_for_schema(columns: Dict[str, set]) -> Dict[str, str]:
    """INSERT statements limited to the optional columns the database actually has.

    ``columns`` maps table name to its column names (information_schema).
    A table missing entirely (tyre_set before the migration) has no statement.
    """
    out = dict(_INSERT_SQL)
    for table, optional in _OPTIONAL_COLS.items():
        have = columns.get(table) or set()
        if table == "tyre_set" and not have:
            out.pop(table, None)
            continue
        cols = [c for c in _TABLE_COLS[table] if c not in optional or c in have]
        out[table] = _insert_sql(table, cols)
    return out


def missing_optional_columns(columns: Dict[str, set]) -> Dict[str, List[str]]:
    return {
        t: [c for c in cols if c not in (columns.get(t) or set())]
        for t, cols in _OPTIONAL_COLS.items()
        if any(c not in (columns.get(t) or set()) for c in cols)
    }


def _probe_columns(conn: Any) -> Dict[str, set]:
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = ANY(%s)",
            (list(_OPTIONAL_COLS),),
        )
        out: Dict[str, set] = {}
        for table, col in cur.fetchall():
            out.setdefault(str(table), set()).add(str(col))
        return out
    finally:
        cur.close()


def _probe_tables(conn: Any, names: List[str]) -> List[str]:
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name = ANY(%s)",
            (names,),
        )
        return [str(r[0]) for r in cur.fetchall()]
    finally:
        cur.close()


def tyre_set_rows(parsed: Dict[str, Any], uid: int) -> List[Dict[str, Any]]:
    """One row per tyre set of the player car (F1 26 packet 12)."""
    ts = parsed.get("tyre_sets")
    if not isinstance(ts, dict):
        return []
    base = {
        "session_uid": uid,
        "vehicle_idx": _player_idx(parsed),
        "session_time": parsed.get("session_time"),
        "frame_id": to_pg_int32(parsed.get("frame_identifier")),
        "fitted_idx": ts.get("fitted_idx"),
    }
    if base["session_time"] is None or base["frame_id"] is None:
        return []
    return [{**base, **{c: s.get(c) for c in _TYRE_SET_COLS if c in s}} for s in ts.get("sets") or []]


def tyre_set_signature(rows: List[Dict[str, Any]]) -> Tuple:
    """Content of a tyre-set snapshot without its timestamp; equal signatures are not stored twice."""
    return tuple(
        tuple(r.get(c) for c in _TYRE_SET_COLS if c not in ("session_uid", "vehicle_idx", "session_time", "frame_id"))
        for r in sorted(rows, key=lambda r: r.get("set_idx") or 0)
    )


def to_pg_session_uid(value: Any) -> Optional[int]:
    """Store game uint64 session_uid as PostgreSQL signed BIGINT."""
    if value is None or value == "":
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    if n >= _INT64_MAX:
        n -= 2**64
    return n


def to_pg_int32(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    if n >= _INT32_MAX:
        n -= 2**32
    return n


def _env_bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _zero(value: Any, default: Any = 0) -> Any:
    if value is None or value == "":
        return default
    return value


def _slim(row: Dict[str, Any], cols: Iterable[str]) -> Dict[str, Any]:
    return {k: row.get(k) for k in cols}


def _coerce_notnull(table: str, row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    for col in _NOTNULL_ZERO.get(table, ()):
        out[col] = _zero(out.get(col), 0)
    return out


def _event_details_json(value: Any) -> str:
    if value is None or value == "":
        return "{}"
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return "{}"
        try:
            json.loads(text)
            return text
        except json.JSONDecodeError:
            return json.dumps({"raw": text})
    return json.dumps(value, default=str)


def _event_type(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return (text + "    ")[:4]


def _tyre_partial_kind(row: Optional[Dict[str, Any]]) -> str:
    """Separate tyre_state sources that share a frame_id.

    Car telemetry writes temperatures, car status writes compound/age,
    car damage writes wear. Same frame must keep all three.
    """
    if not row:
        return "temps"
    if row.get("tyre_wear_fl") is not None:
        return "wear"
    if row.get("tyre_compound_actual") is not None or row.get("tyre_age_laps") is not None:
        return "compound"
    return "temps"


def _flashback_target(parsed: Dict[str, Any]) -> Optional[float]:
    ev = parsed.get("events")
    if not isinstance(ev, dict) or str(ev.get("event_type") or "").strip() != "FLBK":
        return None
    details = ev.get("event_details") or {}
    try:
        return float(details["flashback_session_time"])
    except (KeyError, TypeError, ValueError):
        return None


def _catalog_id(value: Any) -> Optional[int]:
    """driver / team catalog id, or None when unset or outside SMALLINT (65535 = network player)."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if 0 <= n <= _SMALLINT_MAX else None


def _participant_defaults(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"driver_id": None, "team_id": None, "race_number": None, **row}


def _player_idx(parsed: Dict[str, Any]) -> int:
    try:
        return int(parsed.get("player_car_index", 0))
    except (TypeError, ValueError):
        return 0


def parsed_to_pg_rows(
    parsed: Dict[str, Any],
) -> Tuple[List[Tuple[str, Dict[str, Any]]], Dict[str, Any]]:
    """Map parse_f1_packet() output to (pg_table, row) plus a session upsert dict.

    Player-only: participants other than ``player_car_index`` are dropped.
    The player's ``driver_id`` / ``team_id`` are upserted into the driver / team catalog
    when they fit SMALLINT.
    """
    uid = to_pg_session_uid(parsed.get("session_uid"))
    player_idx = _player_idx(parsed)
    session_meta: Dict[str, Any] = {
        "session_uid": uid,
        "track_id": None,
        "session_type": None,
        "total_laps_configured": None,
        "primary_vehicle_idx": player_idx,
        "session_time": parsed.get("session_time"),
        "game_version": parsed.get("packet_format"),
        "sector2_start_m": None,
        "sector3_start_m": None,
        "track_length_m": None,
    }
    out: List[Tuple[str, Dict[str, Any]]] = []
    if uid is None or uid == 0:
        return out, session_meta

    setup = parsed.get("car_setup")
    if isinstance(setup, dict):
        srow = {k: setup.get(k) for k in _CAR_SETUP_COLS}
        srow["session_uid"] = uid
        srow["vehicle_idx"] = player_idx
        out.append(("car_setup", srow))

    for trow in tyre_set_rows(parsed, uid):
        out.append(("tyre_set", trow))

    for mysql_table, raw in parsed_to_db_rows(parsed):
        row = dict(raw)
        row["session_uid"] = to_pg_session_uid(row.get("session_uid")) or uid
        if "frame_id" in row:
            row["frame_id"] = to_pg_int32(row.get("frame_id"))
        pg_table = _MYSQL_TO_PG.get(mysql_table)
        if not pg_table:
            continue

        if mysql_table == "session_data":
            session_meta["track_id"] = raw.get("track_id")
            session_meta["session_type"] = raw.get("session_type")
            session_meta["total_laps_configured"] = raw.get("total_laps")
            session_meta["session_time"] = raw.get("session_time") or session_meta.get("session_time")
            session_meta["sector2_start_m"] = raw.get("sector2_start_m")
            session_meta["sector3_start_m"] = raw.get("sector3_start_m")
            session_meta["track_length_m"] = raw.get("track_length") or None
            cond = _slim(row, _SESSION_CONDITION_COLS)
            cond = _coerce_notnull("session_condition", cond)
            zones = raw.get("marshal_zones")
            cond["marshal_zones"] = json.dumps(zones) if zones else None
            out.append(("session_condition", cond))
            continue

        if mysql_table == "participants":
            try:
                vid = int(row.get("vehicle_idx"))
            except (TypeError, ValueError):
                continue
            if vid != player_idx:
                continue
            name = row.get("name")
            display = name[:64] if isinstance(name, str) and name.strip() else "Player"
            driver_id = _catalog_id(row.get("driver_id"))
            team_id = _catalog_id(row.get("team_id"))
            if driver_id is not None:
                out.append(
                    (
                        "driver",
                        {"driver_id": driver_id, "name": display, "nationality": row.get("nationality")},
                    )
                )
            if team_id is not None:
                out.append(("team", {"team_id": team_id}))
            out.append(
                (
                    "session_participant",
                    {
                        "session_uid": uid,
                        "vehicle_idx": vid,
                        "driver_id": driver_id,
                        "team_id": team_id,
                        "race_number": row.get("race_number"),
                        "display_name": display,
                        "ai_controlled": bool(row.get("ai_controlled")),
                    },
                )
            )
            continue

        if mysql_table == "events":
            et = _event_type(row.get("event_type"))
            if not et:
                continue
            ev = _slim(row, _SESSION_EVENT_COLS)
            ev["event_type"] = et
            ev["event_details"] = _event_details_json(row.get("event_details"))
            out.append(("session_event", ev))
            continue

        cols = _TABLE_COLS.get(pg_table)
        if not cols:
            continue
        slim = _slim(row, cols)
        slim = _coerce_notnull(pg_table, slim)
        if pg_table == "race_state" and slim.get("lap_number") is None:
            continue
        out.append((pg_table, slim))

    return out, session_meta


class TelemetryPgSink:
    """
    Async-style writer: UDP thread enqueues parsed dicts; a worker batches INSERTs.

    Environment:
      F1_PG_ENABLED=1
      F1_PG_HOST, F1_PG_PORT, F1_PG_USER, F1_PG_PASSWORD, F1_PG_DATABASE
      F1_PG_WRITE_EVERY_N=1
      F1_PG_QUEUE_MAX=8000
      F1_PG_BATCH_MS=50
      F1_PG_BATCH_ROWS=250
      F1_PG_OPPONENTS=1     record other cars (only once the opponent tables exist)
    """

    def __init__(
        self,
        *,
        enabled: bool,
        connect_kwargs: Dict[str, Any],
        write_every_n: int = 1,
        queue_max: int = 8000,
        batch_ms: float = 50.0,
        batch_rows: int = 250,
        record_opponents: bool = True,
    ) -> None:
        self._enabled = enabled
        self._connect_kwargs = connect_kwargs
        self._write_every_n = max(1, write_every_n)
        self._batch_ms = max(5.0, batch_ms)
        self._batch_rows = max(10, batch_rows)
        self._queue: queue.Queue[Optional[Dict[str, Any]]] = queue.Queue(maxsize=max(100, queue_max))
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._dropped = 0
        self._flushed_rows = 0
        # tyre_state is written by three packets (telemetry, status, damage) that share
        # one frame_id. The key includes which partial is present so wear and compound
        # are not dropped as duplicates of the temperature row.
        self._last_frame: Dict[Tuple[str, int, int, str], int] = {}
        self._last_tyre_sets: Dict[Tuple[int, int], Tuple] = {}
        # Legacy statements until the live schema has been probed.
        self._insert_sql: Dict[str, str] = insert_sql_for_schema({})
        self._connected = False
        self._last_write_mono: Optional[float] = None
        self._last_error: Optional[str] = None
        self._last_error_mono: Optional[float] = None
        self._last_session_uid: Optional[int] = None
        # Last known lap / MFD values per (session_uid, vehicle_idx) for setup_adjust upserts.
        self._last_lap: Dict[Tuple[int, int], int] = {}
        self._last_mfd: Dict[Tuple[int, int], Dict[str, Any]] = {}
        self._last_setup_sig: Dict[Tuple[int, int], tuple] = {}
        self._record_opponents = record_opponents
        self._opp_tables = False
        self._opp_tracker = OpponentTracker()
        self._opp_pending: Dict[PendingKey, Dict[str, Any]] = {}
        # (session_uid, vehicle_idx, lap after a flashback); written before _opp_pending.
        self._opp_rewinds: List[Tuple[int, int, int]] = []
        self._opp_written = 0
        self._opp_dropped = 0

    def _opponents_active(self) -> bool:
        return self._record_opponents and self._opp_tables

    def get_status(self) -> Dict[str, Any]:
        import time as time_mod

        now = time_mod.monotonic()
        return {
            "enabled": self._enabled,
            "worker_alive": bool(self._worker and self._worker.is_alive()),
            "connected": self._connected,
            "flushed_rows": self._flushed_rows,
            "dropped": self._dropped,
            "queue_size": self._queue.qsize(),
            "last_write_age_s": None if self._last_write_mono is None else round(now - self._last_write_mono, 2),
            "last_error": self._last_error,
            "last_error_age_s": None if self._last_error_mono is None else round(now - self._last_error_mono, 2),
            "session_uid": None if self._last_session_uid is None else session_uid_to_api_str(self._last_session_uid),
            "opponents": {
                "recording": self._opponents_active(),
                "rows_written": self._opp_written,
                "rows_dropped": self._opp_dropped,
                "rows_pending": len(self._opp_pending),
            },
        }

    def _record_error(self, message: str) -> None:
        import time as time_mod

        self._last_error = message[:300]
        self._last_error_mono = time_mod.monotonic()

    @classmethod
    def from_env(cls) -> Optional["TelemetryPgSink"]:
        if not _env_bool("F1_PG_ENABLED", False):
            return None
        try:
            import psycopg  # noqa: F401
        except ImportError:
            logger.error("F1_PG_ENABLED=1 but psycopg is not installed. Run: pip install 'psycopg[binary]'")
            return None
        every_n = max(1, int(os.getenv("F1_PG_WRITE_EVERY_N", "1")))
        qmax = int(os.getenv("F1_PG_QUEUE_MAX", "8000"))
        batch_ms = float(os.getenv("F1_PG_BATCH_MS", "50"))
        batch_rows = int(os.getenv("F1_PG_BATCH_ROWS", "250"))
        return cls(
            enabled=True,
            connect_kwargs=load_pg_kwargs(),
            write_every_n=every_n,
            queue_max=qmax,
            batch_ms=batch_ms,
            batch_rows=batch_rows,
            record_opponents=_env_bool("F1_PG_OPPONENTS", True),
        )

    def start(self) -> None:
        if not self._enabled:
            return
        self._stop.clear()
        self._worker = threading.Thread(target=self._run_worker, daemon=True, name="telemetry-pg-sink")
        self._worker.start()
        logger.info(
            "Postgres telemetry sink started (db=%s, every_n=%s)",
            self._connect_kwargs.get("dbname"),
            self._write_every_n,
        )

    def stop(self) -> None:
        if not self._enabled or not self._worker:
            return
        self._queue.put(None)
        self._stop.set()
        self._worker.join(timeout=5.0)
        self._worker = None
        logger.info("Postgres telemetry sink stopped (dropped_queue=%s)", self._dropped)

    def offer(self, parsed: Dict[str, Any]) -> None:
        if not self._enabled:
            return
        try:
            self._queue.put_nowait(parsed)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            self._dropped += 1
            try:
                self._queue.put_nowait(parsed)
            except queue.Full:
                self._dropped += 1

    def _should_skip_high_rate(self, table: str, frame_id: Optional[int]) -> bool:
        if table not in _HIGH_RATE_TABLES:
            return False
        if self._write_every_n <= 1:
            return False
        if frame_id is None:
            return False
        return (int(frame_id) % self._write_every_n) != 0

    def _is_dup_frame(
        self,
        table: str,
        session_uid: int,
        vehicle_idx: Optional[int],
        frame_id: Any,
        row: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if table in _UPSERT_TABLES or table == "tyre_set" or frame_id is None:
            return False
        try:
            fid = int(frame_id)
        except (TypeError, ValueError):
            return False
        key = (
            table,
            int(session_uid),
            int(vehicle_idx) if vehicle_idx is not None else -1,
            _tyre_partial_kind(row) if table == "tyre_state" else "",
        )
        last = self._last_frame.get(key)
        if last is not None and fid <= last:
            return True
        self._last_frame[key] = fid
        return False

    def setup_adjust_rows(self, parsed: Dict[str, Any], uid: Optional[int]) -> List[Tuple[str, Dict[str, Any]]]:
        """One setup_adjust row when the lap changes or an MFD lever (setup / live bias) changes."""
        if not uid:
            return []
        vid = _player_idx(parsed)
        key = (int(uid), vid)
        lap_changed = False

        rs = parsed.get("race_state")
        if isinstance(rs, dict) and rs.get("lap_number") is not None:
            new_lap = int(rs["lap_number"])
            old_lap = self._last_lap.get(key)
            self._last_lap[key] = new_lap
            lap_changed = old_lap is not None and new_lap != old_lap

        cs = parsed.get("car_setup")
        if isinstance(cs, dict):
            prev = self._last_mfd.get(key, {})
            prev.update(
                {
                    "brake_bias": cs.get("brake_bias"),
                    "on_throttle_diff": cs.get("on_throttle_diff", cs.get("on_throttle")),
                    "off_throttle_diff": cs.get("off_throttle_diff", cs.get("off_throttle")),
                    "front_wing": cs.get("front_wing"),
                    "next_front_wing": cs.get("next_front_wing"),
                    "rear_wing": cs.get("rear_wing"),
                }
            )
            self._last_mfd[key] = prev

        live = parsed.get("car_setup_live")
        live_bias = isinstance(live, dict) and live.get("brake_bias") is not None
        if live_bias:
            prev = self._last_mfd.get(key, {})
            prev["brake_bias"] = live["brake_bias"]
            self._last_mfd[key] = prev

        mfd = self._last_mfd.get(key)
        lap = self._last_lap.get(key)
        if mfd is None or lap is None:
            return []
        if not (isinstance(cs, dict) or live_bias or lap_changed):
            return []

        levers = ("brake_bias", "on_throttle_diff", "front_wing", "next_front_wing", "off_throttle_diff", "rear_wing")
        sig = (lap, *(mfd.get(k) for k in levers))
        if self._last_setup_sig.get(key) == sig:
            return []
        self._last_setup_sig[key] = sig

        st = parsed.get("session_time")
        row = {
            "session_uid": int(uid),
            "vehicle_idx": vid,
            "lap_number": lap,
            "session_time": float(st) if st is not None else 0.0,
            **{k: mfd.get(k) for k in levers},
        }
        return [("setup_adjust", row)]

    def _connect(self):
        import psycopg

        conn = psycopg.connect(**self._connect_kwargs)
        self._use_schema(conn)
        return conn

    def _use_schema(self, conn: Any) -> None:
        try:
            columns = _probe_columns(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            logger.exception("schema probe failed; writing the pre-migration columns only")
            columns = {}
        self._insert_sql = insert_sql_for_schema(columns)
        missing = missing_optional_columns(columns)
        if missing:
            logger.warning(
                "Postgres schema lacks %s; those fields are not stored. Apply database/10_pit_tyre_sets.sql.",
                {t: len(c) for t, c in missing.items()},
            )
        try:
            self._opp_tables = opponent_tables_present(_probe_tables(conn, list(OPPONENT_TABLES)))
            conn.commit()
        except Exception:
            conn.rollback()
            logger.exception("opponent table probe failed; other cars are not recorded")
            self._opp_tables = False
        if not self._record_opponents:
            logger.info("Opponent recording disabled (F1_PG_OPPONENTS=0)")
        elif self._opp_tables:
            logger.info("Recording other cars into opponent_* tables")
        else:
            logger.warning("Opponent tables missing; other cars are not recorded. Apply %s.", OPPONENT_SCHEMA_FILE)

    def _new_tyre_sets(self, rows: List[Tuple[str, Dict[str, Any]]]) -> List[Tuple[str, Dict[str, Any]]]:
        """Drop a tyre-set snapshot identical to the last one stored for that car."""
        sets = [r for t, r in rows if t == "tyre_set"]
        if not sets:
            return rows
        key = (int(sets[0]["session_uid"]), int(sets[0]["vehicle_idx"]))
        sig = tyre_set_signature(sets)
        if self._last_tyre_sets.get(key) == sig:
            return [(t, r) for t, r in rows if t != "tyre_set"]
        self._last_tyre_sets[key] = sig
        return rows

    def _flush(
        self,
        conn: Any,
        batches: Dict[str, List[Dict[str, Any]]],
        session_metas: Dict[int, Dict[str, Any]],
    ) -> bool:
        cur = conn.cursor()
        ok = True
        try:
            # session.track_id is a foreign key; the catalog is filled the first time a circuit appears.
            seen_tracks: set[int] = set()
            for meta in session_metas.values():
                tid = meta.get("track_id")
                if tid is None or int(tid) in seen_tracks:
                    continue
                seen_tracks.add(int(tid))
                name = TRACK_ID_TO_NAME.get(int(tid), f"Track {int(tid)}")
                cur.execute(
                    _UPSERT_TRACK_SQL,
                    {
                        "track_id": int(tid),
                        "name": name,
                        "slug": name.lower().replace(" ", "_").replace("(", "").replace(")", ""),
                        "length_m": meta.get("track_length_m"),
                    },
                )
            for meta in session_metas.values():
                if meta.get("session_uid") is None:
                    continue
                cur.execute(_UPSERT_SESSION_SQL, meta)

            participants: Dict[Tuple[int, int], Dict[str, Any]] = {}
            for meta in session_metas.values():
                uid = meta.get("session_uid")
                vid = meta.get("primary_vehicle_idx")
                if uid is None or vid is None:
                    continue
                participants[(int(uid), int(vid))] = {
                    "session_uid": int(uid),
                    "vehicle_idx": int(vid),
                    "display_name": "Player",
                    "ai_controlled": False,
                }
            for row in batches.get("session_participant") or []:
                uid = row.get("session_uid")
                vid = row.get("vehicle_idx")
                if uid is None or vid is None:
                    continue
                participants[(int(uid), int(vid))] = row
            for table, rows in batches.items():
                if table in ("session_participant", "driver", "team"):
                    continue
                for row in rows:
                    uid = row.get("session_uid")
                    vid = row.get("vehicle_idx")
                    if uid is None or vid is None:
                        continue
                    key = (int(uid), int(vid))
                    participants.setdefault(
                        key,
                        {
                            "session_uid": int(uid),
                            "vehicle_idx": int(vid),
                            "display_name": "Player",
                            "ai_controlled": False,
                        },
                    )
            # Catalog rows first: session_participant.driver_id / team_id reference them.
            drivers = {int(r["driver_id"]): r for r in batches.get("driver") or []}
            for drow in drivers.values():
                cur.execute(_UPSERT_DRIVER_SQL, drow)
            teams = {int(r["team_id"]): r for r in batches.get("team") or []}
            for trow in teams.values():
                cur.execute(_UPSERT_TEAM_SQL, trow)
            for prow in participants.values():
                cur.execute(_UPSERT_PARTICIPANT_SQL, _participant_defaults(prow))

            latest_setup: Dict[Tuple[int, int], Dict[str, Any]] = {}
            for row in batches.get("car_setup") or []:
                latest_setup[(int(row["session_uid"]), int(row["vehicle_idx"]))] = row
            for srow in latest_setup.values():
                cur.execute(_UPSERT_CAR_SETUP_SQL, srow)

            for arow in batches.get("setup_adjust") or []:
                cur.execute(_UPSERT_SETUP_ADJUST_SQL, arow)

            written = 0
            for table, rows in batches.items():
                if not rows or table in _UPSERT_TABLES:
                    continue
                sql = self._insert_sql.get(table)
                if not sql:
                    continue
                cur.executemany(sql, rows)
                written += len(rows)
            conn.commit()
            self._flushed_rows += written
            if written:
                import time as time_mod

                self._last_write_mono = time_mod.monotonic()
                for rows in batches.values():
                    if rows and rows[-1].get("session_uid") is not None:
                        self._last_session_uid = int(rows[-1]["session_uid"])
                        break
            if written and (self._flushed_rows <= written or self._flushed_rows % 500 < written):
                logger.info("Postgres sink flushed %s rows (total=%s)", written, self._flushed_rows)
        except Exception as exc:
            conn.rollback()
            ok = False
            self._record_error(f"flush failed: {exc}")
            logger.exception("Postgres flush failed (%s tables)", len(batches))
        finally:
            cur.close()
        return ok

    def _observe_opponents(self, parsed: Dict[str, Any], uid: Optional[int]) -> None:
        if not self._opponents_active():
            return
        try:
            for table, row in self._opp_tracker.observe(parsed, uid):
                merge_pending(self._opp_pending, table, row)
            rewound = self._opp_tracker.take_rewound()
            if rewound and uid:
                rewind_pending(self._opp_pending, int(uid), rewound)
                self._opp_rewinds += [(int(uid), idx, lap) for idx, lap in rewound.items()]
        except Exception as exc:
            self._record_error(f"opponent tracking failed: {exc}")
            logger.exception("Opponent tracking failed; player recording continues")

    def _flush_opponents(self, conn: Any) -> bool:
        """Upsert buffered opponent rows in their own transaction.

        A failed batch is retried row by row so one bad row does not lose the rest; rows are
        kept for the next flush only when the connection itself is gone.
        """
        if not self._opponents_active():
            return True
        if self._opp_rewinds and not self._flush_opponent_rewinds(conn):
            return False
        if not self._opp_pending:
            return True
        by_table: Dict[str, List[Dict[str, Any]]] = {}
        for (table, _key), row in self._opp_pending.items():
            by_table.setdefault(table, []).append(full_row(table, row))
        cur = conn.cursor()
        try:
            for table in OPPONENT_TABLES:
                if by_table.get(table):
                    cur.executemany(upsert_sql(table), by_table[table])
            conn.commit()
            self._opp_written += sum(len(v) for v in by_table.values())
            self._opp_pending.clear()
            return True
        except Exception as exc:
            conn.rollback()
            if getattr(conn, "closed", False) or getattr(conn, "broken", False):
                self._record_error(f"opponent flush failed, kept for retry: {exc}")
                return False
            logger.warning("Opponent batch failed (%s); retrying row by row", exc)
        finally:
            cur.close()
        for table in OPPONENT_TABLES:
            for row in by_table.get(table) or []:
                cur = conn.cursor()
                try:
                    cur.execute(upsert_sql(table), row)
                    conn.commit()
                    self._opp_written += 1
                except Exception as exc:
                    conn.rollback()
                    self._opp_dropped += 1
                    self._record_error(f"opponent row dropped ({table}): {exc}")
                    logger.warning("Opponent row dropped (%s %s): %s", table, {k: row[k] for k in OPPONENT_TABLES[table].key}, exc)
                finally:
                    cur.close()
        self._opp_pending.clear()
        return True

    def _flush_opponent_rewinds(self, conn: Any) -> bool:
        """Drop opponent laps a flashback took back, before the replayed laps are upserted."""
        rows = list(self._opp_rewinds)
        cur = conn.cursor()
        try:
            cur.executemany(REWIND_DELETE_SQL, rows)
            cur.executemany(REWIND_CLEAR_SQL, rows)
            conn.commit()
            logger.info("Flashback: opponent laps trimmed for %s cars", len(rows))
        except Exception as exc:
            conn.rollback()
            if getattr(conn, "closed", False) or getattr(conn, "broken", False):
                self._record_error(f"opponent flashback trim failed, kept for retry: {exc}")
                return False
            self._record_error(f"opponent flashback trim failed: {exc}")
            logger.exception("Opponent flashback trim failed; laps after the rewind may remain")
        finally:
            cur.close()
        self._opp_rewinds.clear()
        return True

    def _apply_flashback(self, conn: Any, session_uid: int, target_time: float) -> None:
        cur = conn.cursor()
        try:
            deleted = 0
            self._last_tyre_sets = {k: v for k, v in self._last_tyre_sets.items() if k[0] != session_uid}
            for table in (t for t in _FLASHBACK_TABLES if t in self._insert_sql):
                keep = " AND event_type <> 'FLBK'" if table == "session_event" else ""
                cur.execute(
                    f"DELETE FROM {table} WHERE session_uid = %s AND session_time > %s{keep}",
                    (session_uid, target_time),
                )
                deleted += cur.rowcount or 0
            if self._opponents_active():
                # The stint history is resent in full and a final classification is sent again
                # at the flag. Opponent laps are trimmed at the next Lap Data, once each car's
                # lap after the rewind is known.
                for table in ("opponent_stint", "opponent_result"):
                    cur.execute(f"DELETE FROM {table} WHERE session_uid = %s", (session_uid,))
                    deleted += cur.rowcount or 0
                self._opp_tracker.reset_session(session_uid, target_time)
            conn.commit()
            logger.info(
                "Flashback session=%s to t=%.3f: removed %s rewound rows", session_uid, target_time, deleted
            )
        except Exception:
            conn.rollback()
            logger.exception("Flashback cleanup failed (session=%s)", session_uid)
        finally:
            cur.close()

    def _empty_batches(self) -> Dict[str, List[Dict[str, Any]]]:
        keys = list(_INSERT_SQL.keys()) + list(_UPSERT_TABLES)
        return {t: [] for t in keys}

    def _run_worker(self) -> None:
        import time as time_mod

        batches = self._empty_batches()
        session_metas: Dict[int, Dict[str, Any]] = {}

        def try_connect() -> Any:
            try:
                c = self._connect()
                logger.info("Postgres connected to %s", self._connect_kwargs.get("dbname"))
                self._connected = True
                return c
            except Exception as exc:
                logger.exception("Postgres connect failed")
                self._connected = False
                self._record_error(f"connect failed: {exc}")
                return None

        conn: Any = try_connect()
        next_flush = time_mod.monotonic() + self._batch_ms / 1000.0

        while True:
            wait = next_flush - time_mod.monotonic()
            timeout = 0.25
            if wait > 0:
                timeout = min(0.25, max(0.02, wait))

            try:
                item = self._queue.get(timeout=timeout)
            except queue.Empty:
                item = _SKIP
            else:
                if item is None:
                    break

            if isinstance(item, dict):
                from telemetry.formation_hold import REGISTRY as _formation

                item = _formation.apply_parsed(item)
                rows, meta = parsed_to_pg_rows(item)
                rows = _formation.filter_pg_rows(item, rows)
                rows = self._new_tyre_sets(rows)
                uid = meta.get("session_uid")
                rows.extend(self.setup_adjust_rows(item, uid))
                flashback_t = _flashback_target(item)
                if flashback_t is not None and uid:
                    pending = {k: list(v) for k, v in batches.items() if v}
                    if conn and (pending or session_metas):
                        self._flush(conn, pending, session_metas)
                    for k in pending:
                        batches[k].clear()
                    session_metas.clear()
                    if conn:
                        self._flush_opponents(conn)
                        self._apply_flashback(conn, int(uid), flashback_t)
                self._observe_opponents(item, uid)
                if uid is not None:
                    # Keep every key the upsert binds: only the session packet carries track/laps/sectors,
                    # and a batch without one must still send them (as NULL; the upsert COALESCEs).
                    prev = session_metas.get(int(uid), {})
                    session_metas[int(uid)] = {
                        k: (v if v is not None else prev.get(k)) for k, v in meta.items()
                    }
                fid_raw = item.get("frame_identifier")
                fid = to_pg_int32(fid_raw) if fid_raw is not None else None
                # m_overallFrameIdentifier keeps increasing across flashbacks; frame_identifier rewinds.
                overall_fid = item.get("overall_frame_identifier", fid_raw)
                for table, row in rows:
                    if self._should_skip_high_rate(table, fid):
                        continue
                    if self._is_dup_frame(
                        table,
                        int(row.get("session_uid") or 0),
                        row.get("vehicle_idx"),
                        overall_fid,
                        row,
                    ):
                        continue
                    batches[table].append(row)
                    if len(batches[table]) >= self._batch_rows:
                        pending = {table: list(batches[table])}
                        if conn and not self._flush(conn, pending, session_metas):
                            try:
                                conn.close()
                            except Exception:
                                pass
                            conn = None
                            self._connected = False
                        batches[table].clear()
                        session_metas.clear()

            now = time_mod.monotonic()
            if now >= next_flush:
                pending = {k: list(v) for k, v in batches.items() if v}
                if pending or session_metas:
                    if conn:
                        if not self._flush(conn, pending, session_metas):
                            try:
                                conn.close()
                            except Exception:
                                pass
                            conn = None
                            self._connected = False
                    for k in pending:
                        batches[k].clear()
                    session_metas.clear()
                if conn and (self._opp_pending or self._opp_rewinds) and not self._flush_opponents(conn):
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
                    self._connected = False
                if conn is None:
                    conn = try_connect()
                next_flush = now + self._batch_ms / 1000.0

        if conn:
            pending = {k: list(v) for k, v in batches.items() if v}
            if pending or session_metas:
                self._flush(conn, pending, session_metas)
            self._flush_opponents(conn)
            try:
                conn.close()
            except Exception:
                pass
        self._connected = False


def create_pg_sink_from_env() -> Optional[TelemetryPgSink]:
    sink = TelemetryPgSink.from_env()
    if sink:
        sink.start()
    return sink
