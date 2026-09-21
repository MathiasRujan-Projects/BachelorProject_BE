"""
PostgreSQL telemetry sink — Personal Track Engineer.

Replaces mysql_sink.py.  The UDP worker thread enqueues parsed dicts produced
by parser.parse_f1_packet(); a dedicated sink thread batches them and flushes
to PostgreSQL via psycopg3.

Schema layer mapping (old MySQL table → new PostgreSQL table(s)):
    driver_inputs  → driver_input
    tyre_data      → tyre_state
    strategy_data  → strategy_state
    race_state     → race_state          (name unchanged)
    car_motion     → car_motion          (name unchanged)
    car_damage     → car_damage          (name unchanged)
    session_data   → session (upsert) + track (upsert) + session_condition (INSERT)
    events         → session_event
    participants   → driver (upsert) + team (upsert) + session_participant (upsert)

Environment variables:
    F1_PG_ENABLED         1 / true / yes / on  (default off)
    F1_PG_HOST            default 127.0.0.1
    F1_PG_PORT            default 5433
    F1_PG_USER            default postgres
    F1_PG_PASSWORD        default postgres
    F1_PG_DATABASE        default telemetry
    F1_PG_WRITE_EVERY_N   keep 1-in-N high-rate rows (default 1 = keep all)
    F1_PG_QUEUE_MAX       max items in the in-process queue (default 8000)
    F1_PG_BATCH_MS        flush interval in ms (default 50)
    F1_PG_BATCH_ROWS      max rows per table per flush (default 250)

Deduplication:
    Maintains an in-memory dict  {(session_uid, vehicle_idx): last_frame_id}.
    For session_condition (no vehicle_idx) the key is (session_uid, -1).
    Any frame_id <= the cached last value is silently discarded before queueing.
    The cache is O(1) per row and resets on process restart (first frame after
    restart is always inserted; ON CONFLICT guards on the upsert tables absorb
    the rare duplicate).
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
from typing import Any, Dict, List, Optional, Set, Tuple

from telemetry.parser import (
    TRACK_ID_TO_NAME,
    participant_rows_for_mysql,
    row_for_mysql_table,
    session_uid_to_pg,
)

_SKIP = object()
logger = logging.getLogger("telemetry.pg_sink")

# ---------------------------------------------------------------------------
# Tables subsampled by F1_PG_WRITE_EVERY_N (high-frequency tick-rate tables)
# ---------------------------------------------------------------------------
_HIGH_RATE_TABLES = frozenset(
    {"driver_input", "tyre_state", "strategy_state", "race_state", "car_motion", "car_damage"}
)

# ---------------------------------------------------------------------------
# Track slug helper (used when upserting the track table)
# ---------------------------------------------------------------------------
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(name: str) -> str:
    return _SLUG_RE.sub("_", name.lower()).strip("_")


# ---------------------------------------------------------------------------
# SQL — INSERT statements for the eight time-series tables.
# Positional %s params; value tuples extracted by _row_* functions below.
# ---------------------------------------------------------------------------

_SQL_DRIVER_INPUT = """
INSERT INTO driver_input
    (session_uid, vehicle_idx, session_time, frame_id,
     speed, throttle, brake, steer, clutch, gear, engine_rpm, drs, suggested_gear)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

_SQL_TYRE_STATE = """
INSERT INTO tyre_state
    (session_uid, vehicle_idx, session_time, frame_id,
     tyre_wear_fl, tyre_wear_fr, tyre_wear_rl, tyre_wear_rr,
     tyre_temp_surface_fl, tyre_temp_surface_fr, tyre_temp_surface_rl, tyre_temp_surface_rr,
     tyre_temp_inner_fl, tyre_temp_inner_fr, tyre_temp_inner_rl, tyre_temp_inner_rr,
     tyre_pressure_fl, tyre_pressure_fr, tyre_pressure_rl, tyre_pressure_rr,
     tyre_age_laps, tyre_compound_actual, tyre_compound_visual)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

_SQL_STRATEGY_STATE = """
INSERT INTO strategy_state
    (session_uid, vehicle_idx, session_time, frame_id,
     fuel_in_tank, fuel_capacity, fuel_remaining_laps, fuel_mix,
     ers_energy, ers_deploy_mode, ers_harvested_mguk, ers_harvested_mguh, ers_deployed_this_lap)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

_SQL_RACE_STATE = """
INSERT INTO race_state
    (session_uid, vehicle_idx, session_time, frame_id,
     lap_number, lap_distance, total_distance, current_lap_time, last_lap_time,
     sector, position, delta_to_car_in_front, delta_to_leader,
     pit_status, num_pit_stops, penalties, warnings, result_status, driver_status)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

_SQL_CAR_MOTION = """
INSERT INTO car_motion
    (session_uid, vehicle_idx, session_time, frame_id,
     pos_x, pos_y, pos_z, vel_x, vel_y, vel_z,
     g_force_lat, g_force_long, g_force_vert, yaw, pitch, roll)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

_SQL_CAR_DAMAGE = """
INSERT INTO car_damage
    (session_uid, vehicle_idx, session_time, frame_id,
     tyre_damage_fl, tyre_damage_fr, tyre_damage_rl, tyre_damage_rr,
     front_wing_damage, rear_wing_damage, floor_damage, diffuser_damage,
     sidepod_damage, engine_damage, gearbox_damage)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

_SQL_SESSION_CONDITION = """
INSERT INTO session_condition
    (session_uid, session_time, frame_id,
     weather, track_temperature, air_temperature,
     session_time_left, session_duration, safety_car_status,
     sector1_flag, sector2_flag, sector3_flag, marshal_zones)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
"""

_SQL_SESSION_EVENT = """
INSERT INTO session_event
    (session_uid, vehicle_idx, other_vehicle_idx, session_time, frame_id,
     lap_number, event_type, event_details)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
"""

# ---------------------------------------------------------------------------
# SQL — upserts for reference and session-entity tables
# ---------------------------------------------------------------------------

# Minimal session guard: ensure a row exists so FK constraints from other
# tables (driver_input, tyre_state, …) do not fail when a session_data packet
# has not yet been processed.
_SQL_SESSION_ENSURE = """
INSERT INTO session (session_uid, first_seen_at, last_seen_at)
VALUES (%s, now(), now())
ON CONFLICT (session_uid) DO NOTHING
"""

# Full session upsert from a session_data packet.
_SQL_SESSION_UPSERT = """
INSERT INTO session
    (session_uid, track_id, session_type, total_laps_configured,
     first_seen_at, last_seen_at, first_session_time, last_session_time,
     sector2_start_m, sector3_start_m)
VALUES (%s, %s, %s, %s, now(), now(), %s, %s, %s, %s)
ON CONFLICT (session_uid) DO UPDATE SET
    track_id               = EXCLUDED.track_id,
    session_type           = EXCLUDED.session_type,
    total_laps_configured  = EXCLUDED.total_laps_configured,
    last_seen_at           = now(),
    first_session_time     = LEAST(session.first_session_time, EXCLUDED.first_session_time),
    last_session_time      = GREATEST(session.last_session_time, EXCLUDED.last_session_time),
    sector2_start_m        = COALESCE(EXCLUDED.sector2_start_m, session.sector2_start_m),
    sector3_start_m        = COALESCE(EXCLUDED.sector3_start_m, session.sector3_start_m)
"""

_SQL_TRACK_UPSERT = """
INSERT INTO track (track_id, name, slug, length_m)
VALUES (%s, %s, %s, %s)
ON CONFLICT (track_id) DO UPDATE SET
    name     = EXCLUDED.name,
    length_m = COALESCE(EXCLUDED.length_m, track.length_m)
"""

_SQL_DRIVER_UPSERT = """
INSERT INTO driver (driver_id, name, nationality)
VALUES (%s, %s, %s)
ON CONFLICT (driver_id) DO UPDATE SET
    name        = EXCLUDED.name,
    nationality = EXCLUDED.nationality
"""

_SQL_TEAM_UPSERT = """
INSERT INTO team (team_id, name)
VALUES (%s, %s)
ON CONFLICT (team_id) DO NOTHING
"""

_SQL_PARTICIPANT_UPSERT = """
INSERT INTO session_participant
    (session_uid, vehicle_idx, driver_id, team_id, race_number, display_name,
     ai_controlled, first_seen_at, last_updated_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, now(), now())
ON CONFLICT (session_uid, vehicle_idx) DO UPDATE SET
    driver_id       = EXCLUDED.driver_id,
    team_id         = EXCLUDED.team_id,
    race_number     = EXCLUDED.race_number,
    display_name    = EXCLUDED.display_name,
    ai_controlled   = EXCLUDED.ai_controlled,
    last_updated_at = now()
"""


_SQL_CAR_SETUP_UPSERT = """
INSERT INTO car_setup
    (session_uid, vehicle_idx,
     front_wing, rear_wing, on_throttle_diff, off_throttle_diff,
     front_camber, rear_camber, front_toe, rear_toe,
     front_suspension, rear_suspension, front_anti_roll_bar, rear_anti_roll_bar,
     front_ride_height, rear_ride_height, brake_pressure, brake_bias, engine_braking,
     tyre_pressure_fl, tyre_pressure_fr, tyre_pressure_rl, tyre_pressure_rr,
     ballast, fuel_load, first_seen_at, last_updated_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
        %s, %s, %s, %s, %s, %s, now(), now())
ON CONFLICT (session_uid, vehicle_idx) DO UPDATE SET
    front_wing          = EXCLUDED.front_wing,
    rear_wing           = EXCLUDED.rear_wing,
    on_throttle_diff    = EXCLUDED.on_throttle_diff,
    off_throttle_diff   = EXCLUDED.off_throttle_diff,
    front_camber        = EXCLUDED.front_camber,
    rear_camber         = EXCLUDED.rear_camber,
    front_toe           = EXCLUDED.front_toe,
    rear_toe            = EXCLUDED.rear_toe,
    front_suspension    = EXCLUDED.front_suspension,
    rear_suspension     = EXCLUDED.rear_suspension,
    front_anti_roll_bar = EXCLUDED.front_anti_roll_bar,
    rear_anti_roll_bar  = EXCLUDED.rear_anti_roll_bar,
    front_ride_height   = EXCLUDED.front_ride_height,
    rear_ride_height    = EXCLUDED.rear_ride_height,
    brake_pressure      = EXCLUDED.brake_pressure,
    brake_bias          = EXCLUDED.brake_bias,
    engine_braking      = EXCLUDED.engine_braking,
    tyre_pressure_fl    = EXCLUDED.tyre_pressure_fl,
    tyre_pressure_fr    = EXCLUDED.tyre_pressure_fr,
    tyre_pressure_rl    = EXCLUDED.tyre_pressure_rl,
    tyre_pressure_rr    = EXCLUDED.tyre_pressure_rr,
    ballast             = EXCLUDED.ballast,
    fuel_load           = EXCLUDED.fuel_load,
    last_updated_at     = now()
"""

_SQL_SETUP_ADJUST_UPSERT = """
INSERT INTO setup_adjust
    (session_uid, vehicle_idx, lap_number, session_time,
     brake_bias, on_throttle_diff, front_wing, next_front_wing,
     off_throttle_diff, rear_wing, created_at, last_updated_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), now())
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


# ---------------------------------------------------------------------------
# Row extraction helpers  (parser dict → positional tuple for INSERT)
# ---------------------------------------------------------------------------

def _row_driver_input(r: Dict) -> tuple:
    return (
        r["session_uid"], r["vehicle_idx"], r["session_time"], r["frame_id"],
        r["speed"], r["throttle"], r["brake"], r["steer"], r["clutch"],
        r["gear"], r["engine_rpm"], r["drs"], r["suggested_gear"],
    )


def _row_tyre_state(r: Dict) -> tuple:
    return (
        r["session_uid"], r["vehicle_idx"], r["session_time"], r["frame_id"],
        r.get("tyre_wear_fl"), r.get("tyre_wear_fr"), r.get("tyre_wear_rl"), r.get("tyre_wear_rr"),
        r.get("tyre_temp_surface_fl"), r.get("tyre_temp_surface_fr"),
        r.get("tyre_temp_surface_rl"), r.get("tyre_temp_surface_rr"),
        r.get("tyre_temp_inner_fl"), r.get("tyre_temp_inner_fr"),
        r.get("tyre_temp_inner_rl"), r.get("tyre_temp_inner_rr"),
        r.get("tyre_pressure_fl"), r.get("tyre_pressure_fr"),
        r.get("tyre_pressure_rl"), r.get("tyre_pressure_rr"),
        r.get("tyre_age_laps"), r.get("tyre_compound_actual"), r.get("tyre_compound_visual"),
    )


def _row_strategy_state(r: Dict) -> tuple:
    return (
        r["session_uid"], r["vehicle_idx"], r["session_time"], r["frame_id"],
        r["fuel_in_tank"], r["fuel_capacity"], r["fuel_remaining_laps"], r["fuel_mix"],
        r["ers_energy"], r["ers_deploy_mode"],
        r["ers_harvested_mguk"], r["ers_harvested_mguh"], r["ers_deployed_this_lap"],
    )


def _row_race_state(r: Dict) -> tuple:
    return (
        r["session_uid"], r["vehicle_idx"], r["session_time"], r["frame_id"],
        r["lap_number"], r["lap_distance"], r["total_distance"],
        r["current_lap_time"], r["last_lap_time"],
        r["sector"], r["position"],
        r["delta_to_car_in_front"], r["delta_to_leader"],
        r["pit_status"], r["num_pit_stops"],
        r["penalties"], r["warnings"],
        r["result_status"], r["driver_status"],
    )


def _row_car_motion(r: Dict) -> tuple:
    return (
        r["session_uid"], r["vehicle_idx"], r["session_time"], r["frame_id"],
        r["pos_x"], r["pos_y"], r["pos_z"],
        r["vel_x"], r["vel_y"], r["vel_z"],
        r["g_force_lat"], r["g_force_long"], r["g_force_vert"],
        r["yaw"], r["pitch"], r["roll"],
    )


def _row_car_damage(r: Dict) -> tuple:
    return (
        r["session_uid"], r["vehicle_idx"], r["session_time"], r["frame_id"],
        r["tyre_damage_fl"], r["tyre_damage_fr"], r["tyre_damage_rl"], r["tyre_damage_rr"],
        r["front_wing_damage"], r["rear_wing_damage"], r["floor_damage"],
        r["diffuser_damage"], r["sidepod_damage"], r["engine_damage"], r["gearbox_damage"],
    )


def _row_session_condition(r: Dict) -> tuple:
    zones = r.get("marshal_zones") or []
    if not isinstance(zones, str):
        zones = json.dumps(zones)
    return (
        r["session_uid"], r["session_time"], r["frame_id"],
        r["weather"], r["track_temperature"], r["air_temperature"],
        r["session_time_left"], r["session_duration"], r["safety_car_status"],
        int(r.get("sector1_flag") or 0),
        int(r.get("sector2_flag") or 0),
        int(r.get("sector3_flag") or 0),
        zones,
    )


def _row_session_event(r: Dict) -> tuple:
    return (
        r["session_uid"], r.get("vehicle_idx"), r.get("other_vehicle_idx"),
        r["session_time"], r["frame_id"],
        r.get("lap_number"), r["event_type"],
        r.get("event_details") or "{}",
    )


def _row_car_setup(r: Dict) -> tuple:
    return (
        r["session_uid"], r["vehicle_idx"],
        r["front_wing"], r["rear_wing"],
        r.get("on_throttle_diff", r.get("on_throttle")),
        r.get("off_throttle_diff", r.get("off_throttle")),
        r["front_camber"], r["rear_camber"], r["front_toe"], r["rear_toe"],
        r["front_suspension"], r["rear_suspension"],
        r["front_anti_roll_bar"], r["rear_anti_roll_bar"],
        r["front_ride_height"], r["rear_ride_height"],
        r["brake_pressure"], r["brake_bias"], r["engine_braking"],
        r["tyre_pressure_fl"], r["tyre_pressure_fr"],
        r["tyre_pressure_rl"], r["tyre_pressure_rr"],
        r["ballast"], r["fuel_load"],
    )


# ---------------------------------------------------------------------------
# Ops types — internal representation of a single persistence operation
# ---------------------------------------------------------------------------
# Each op is (op_type, data_tuple_or_dict)
# op_type strings match the keys in the batches dict inside _run_worker.

_OP_DRIVER_INPUT       = "driver_input"
_OP_TYRE_STATE         = "tyre_state"
_OP_STRATEGY_STATE     = "strategy_state"
_OP_RACE_STATE         = "race_state"
_OP_CAR_MOTION         = "car_motion"
_OP_CAR_DAMAGE         = "car_damage"
_OP_SESSION_CONDITION  = "session_condition"
_OP_SESSION_EVENT      = "session_event"
_OP_SESSION_UPSERT     = "session_upsert"
_OP_TRACK_UPSERT       = "track_upsert"
_OP_DRIVER_UPSERT      = "driver_upsert"
_OP_TEAM_UPSERT        = "team_upsert"
_OP_PARTICIPANT_UPSERT = "participant_upsert"
_OP_CAR_SETUP_UPSERT   = "car_setup_upsert"
_OP_SETUP_ADJUST       = "setup_adjust"


# ---------------------------------------------------------------------------
# parsed dict → list of (op_type, row_tuple) pairs
# ---------------------------------------------------------------------------

_TYRE_NULLS: Dict[str, None] = {k: None for k in (
    "tyre_wear_fl", "tyre_wear_fr", "tyre_wear_rl", "tyre_wear_rr",
    "tyre_temp_surface_fl", "tyre_temp_surface_fr", "tyre_temp_surface_rl", "tyre_temp_surface_rr",
    "tyre_temp_inner_fl", "tyre_temp_inner_fr", "tyre_temp_inner_rl", "tyre_temp_inner_rr",
    "tyre_pressure_fl", "tyre_pressure_fr", "tyre_pressure_rl", "tyre_pressure_rr",
    "tyre_age_laps", "tyre_compound_actual", "tyre_compound_visual",
)}


def _truncate(s: Optional[str], max_len: int = 64) -> Optional[str]:
    if isinstance(s, str) and len(s) > max_len:
        return s[:max_len]
    return s


def parsed_to_pg_ops(parsed: Dict[str, Any]) -> List[Tuple[str, tuple]]:
    """Convert a single parse_f1_packet() result to a list of (op_type, row) pairs."""
    out: List[Tuple[str, tuple]] = []

    vid = int(parsed.get("player_car_index", 0))

    # ── driver_input ─────────────────────────────────────────────────────────
    if "driver_inputs" in parsed:
        r = row_for_mysql_table("driver_inputs", parsed)
        if r:
            out.append((_OP_DRIVER_INPUT, _row_driver_input(r)))

    # ── tyre_state ────────────────────────────────────────────────────────────
    if "tyre_data" in parsed:
        r = row_for_mysql_table("tyre_data", parsed)
        if r:
            out.append((_OP_TYRE_STATE, _row_tyre_state(r)))
    elif "tyre_wear_partial" in parsed:
        tw = parsed["tyre_wear_partial"]
        if isinstance(tw, dict):
            base = {
                "session_uid": parsed.get("session_uid"),
                "session_time": parsed.get("session_time"),
                "frame_id": parsed.get("frame_identifier"),
                "vehicle_idx": vid,
            }
            out.append((_OP_TYRE_STATE, _row_tyre_state({**base, **_TYRE_NULLS, **tw})))
    elif "tyre_status" in parsed:
        ts = parsed["tyre_status"]
        if isinstance(ts, dict):
            base = {
                "session_uid": parsed.get("session_uid"),
                "session_time": parsed.get("session_time"),
                "frame_id": parsed.get("frame_identifier"),
                "vehicle_idx": vid,
            }
            out.append((_OP_TYRE_STATE, _row_tyre_state({**base, **_TYRE_NULLS, **ts})))

    # ── strategy_state ────────────────────────────────────────────────────────
    if "strategy_data" in parsed:
        r = row_for_mysql_table("strategy_data", parsed)
        if r:
            out.append((_OP_STRATEGY_STATE, _row_strategy_state(r)))

    # ── race_state ────────────────────────────────────────────────────────────
    if "race_state" in parsed:
        r = row_for_mysql_table("race_state", parsed)
        if r:
            out.append((_OP_RACE_STATE, _row_race_state(r)))

    # ── car_motion ────────────────────────────────────────────────────────────
    if "car_motion" in parsed:
        r = row_for_mysql_table("car_motion", parsed)
        if r:
            out.append((_OP_CAR_MOTION, _row_car_motion(r)))

    # ── car_damage ────────────────────────────────────────────────────────────
    if "car_damage" in parsed:
        r = row_for_mysql_table("car_damage", parsed)
        if r:
            out.append((_OP_CAR_DAMAGE, _row_car_damage(r)))

    # ── session_data → session upsert + track upsert + session_condition ──────
    if "session_data" in parsed:
        sd = row_for_mysql_table("session_data", parsed)
        if sd:
            track_id = sd.get("track_id")
            track_name = TRACK_ID_TO_NAME.get(int(track_id), f"Track {track_id}") if track_id is not None else "Unknown"
            track_slug = _slugify(track_name)

            # Full session upsert (session_uid, track_id, session_type, total_laps, st, st)
            s2 = sd.get("sector2_start_m") or None
            s3 = sd.get("sector3_start_m") or None
            if s2 is not None and float(s2) <= 0:
                s2 = None
            if s3 is not None and float(s3) <= 0:
                s3 = None
            out.append((_OP_SESSION_UPSERT, (
                sd.get("session_uid"),
                track_id,
                sd.get("session_type"),
                sd.get("total_laps"),
                sd.get("session_time"),
                sd.get("session_time"),
                s2,
                s3,
            )))

            # Track upsert (track_id, name, slug, length_m)
            out.append((_OP_TRACK_UPSERT, (
                track_id,
                track_name,
                track_slug,
                sd.get("track_length"),
            )))

            # session_condition INSERT
            out.append((_OP_SESSION_CONDITION, _row_session_condition(sd)))

    # ── session_event ─────────────────────────────────────────────────────────
    if "events" in parsed:
        r = row_for_mysql_table("events", parsed)
        if r:
            out.append((_OP_SESSION_EVENT, _row_session_event(r)))

    # ── participants → driver + team + session_participant upserts ────────────
    if "participants" in parsed:
        for p in participant_rows_for_mysql(parsed):
            if not p.get("session_uid"):
                continue

            # driver_id = 65535 (0xFFFF) means human/network player per F1 spec.
            # PostgreSQL smallint only holds up to 32767, so clamp to None for
            # any out-of-range value to avoid a DataError that would abort the
            # entire executemany and leave the driver table empty.
            did_raw = p.get("driver_id")
            did = did_raw if (did_raw is not None and did_raw < 32768) else None

            tid_raw = p.get("team_id")
            tid = tid_raw if (tid_raw is not None and tid_raw < 32768) else None

            if did is not None:
                out.append((_OP_DRIVER_UPSERT, (
                    did,
                    _truncate(p.get("name")),
                    p.get("nationality"),
                )))
            # Ensure team exists (name unknown from UDP; filled by manual catalog)
            if tid is not None:
                out.append((_OP_TEAM_UPSERT, (
                    tid,
                    None,
                )))
            # Session_participant upsert
            out.append((_OP_PARTICIPANT_UPSERT, (
                p["session_uid"],
                p["vehicle_idx"],
                did,
                tid,
                p.get("race_number"),
                _truncate(p.get("name")),
                bool(p.get("ai_controlled", 0)),
            )))

    # ── car_setup (packet 5) ─────────────────────────────────────────────────
    if "car_setup" in parsed:
        r = row_for_mysql_table("car_setup", parsed)
        if r:
            out.append((_OP_CAR_SETUP_UPSERT, _row_car_setup(r)))

    return out


# ---------------------------------------------------------------------------
# Env helpers
# ---------------------------------------------------------------------------

def _env_bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# TelemetryPgSink
# ---------------------------------------------------------------------------

class TelemetryPgSink:
    """
    Async-style writer: the UDP thread enqueues parsed dicts; a background
    worker batches them and flushes to PostgreSQL.

    API is drop-in compatible with TelemetryMysqlSink (start / stop / offer).
    """

    def __init__(
        self,
        *,
        enabled: bool,
        write_every_n: int = 1,
        queue_max: int = 8000,
        batch_ms: float = 50.0,
        batch_rows: int = 250,
    ) -> None:
        self._enabled = enabled
        self._write_every_n = max(1, write_every_n)
        self._batch_ms = max(5.0, batch_ms)
        self._batch_rows = max(10, batch_rows)
        self._queue: queue.Queue[Optional[Dict[str, Any]]] = queue.Queue(maxsize=max(100, queue_max))
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._dropped = 0

        # Deduplication cache: {(session_uid, vehicle_idx, packet_id): last_frame_id}
        # packet_id distinguishes packet types so different packet types at the
        # same frame_id are never blocked by each other.
        self._dedup: Dict[Tuple[int, int, int], int] = {}
        # Last known lap / MFD values for per-lap setup_adjust upserts.
        self._last_lap: Dict[Tuple[int, int], int] = {}
        self._last_mfd: Dict[Tuple[int, int], Dict[str, Any]] = {}
        self._last_setup_sig: Dict[Tuple[int, int], tuple] = {}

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
            write_every_n=every_n,
            queue_max=qmax,
            batch_ms=batch_ms,
            batch_rows=batch_rows,
        )

    def start(self) -> None:
        if not self._enabled:
            return
        self._stop.clear()
        self._worker = threading.Thread(
            target=self._run_worker, daemon=True, name="telemetry-pg-sink"
        )
        self._worker.start()
        logger.info(
            "PostgreSQL telemetry sink started (every_n=%s, batch_ms=%s)",
            self._write_every_n,
            self._batch_ms,
        )

    def stop(self) -> None:
        if not self._enabled or not self._worker:
            return
        self._queue.put(None)
        self._stop.set()
        self._worker.join(timeout=5.0)
        self._worker = None
        logger.info("PostgreSQL telemetry sink stopped (queue_dropped=%s)", self._dropped)

    def offer(self, parsed: Dict[str, Any]) -> None:
        if not self._enabled:
            return

        # Defence in depth: F1 uint64 sessionUID must fit PostgreSQL signed BIGINT.
        raw_uid = parsed.get("session_uid")
        if raw_uid is not None:
            coerced = session_uid_to_pg(int(raw_uid))
            if coerced != raw_uid:
                parsed = {**parsed, "session_uid": coerced}
                sd = parsed.get("session_data")
                if isinstance(sd, dict) and sd.get("session_uid") is not None:
                    parsed = {
                        **parsed,
                        "session_data": {**sd, "session_uid": coerced},
                    }

        # Application-level deduplication — O(1) per row.
        # Key includes packet_id so different packet types at the same frame_id
        # are NOT deduplicated against each other (each packet type is its own
        # logical record even when the game sends them in the same UDP burst).
        session_uid = parsed.get("session_uid")
        frame_id = parsed.get("frame_identifier")
        if session_uid and frame_id is not None:
            vid = int(parsed.get("player_car_index", 0))
            pid = int(parsed.get("packet_id", -1))
            key = (int(session_uid), vid, pid)
            last = self._dedup.get(key, -1)
            if int(frame_id) <= last:
                return  # duplicate or out-of-order
            self._dedup[key] = int(frame_id)

            # Prevent unbounded dict growth across very long deployments
            if len(self._dedup) > 50_000:
                # Keep the most recent half by removing the oldest half
                half = len(self._dedup) // 2
                keys_to_remove = list(self._dedup.keys())[:half]
                for k in keys_to_remove:
                    del self._dedup[k]

        try:
            self._queue.put_nowait(parsed)
        except queue.Full:
            # Drop oldest item and re-try once
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            self._dropped += 1
            try:
                self._queue.put_nowait(parsed)
            except queue.Full:
                self._dropped += 1

    def setup_adjust_ops(self, parsed: Dict[str, Any]) -> List[Tuple[str, tuple]]:
        """Emit a setup_adjust upsert when lap or MFD values are known."""
        uid = parsed.get("session_uid")
        if uid is None:
            return []
        vid = int(parsed.get("player_car_index", 0))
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
                    "on_throttle_diff": cs.get("on_throttle", cs.get("on_throttle_diff")),
                    "off_throttle_diff": cs.get("off_throttle", cs.get("off_throttle_diff")),
                    "front_wing": cs.get("front_wing"),
                    "next_front_wing": cs.get("next_front_wing"),
                    "rear_wing": cs.get("rear_wing"),
                }
            )
            self._last_mfd[key] = prev

        live = parsed.get("car_setup_live")
        if isinstance(live, dict) and live.get("brake_bias") is not None:
            prev = self._last_mfd.get(key, {})
            prev["brake_bias"] = live["brake_bias"]
            self._last_mfd[key] = prev

        mfd = self._last_mfd.get(key)
        lap = self._last_lap.get(key)
        if mfd is None or lap is None:
            return []

        should_write = isinstance(cs, dict) or (
            isinstance(live, dict) and live.get("brake_bias") is not None
        ) or lap_changed
        if not should_write:
            return []

        sig = (
            lap,
            mfd.get("brake_bias"),
            mfd.get("on_throttle_diff"),
            mfd.get("front_wing"),
            mfd.get("next_front_wing"),
            mfd.get("off_throttle_diff"),
            mfd.get("rear_wing"),
        )
        if self._last_setup_sig.get(key) == sig:
            return []
        self._last_setup_sig[key] = sig

        st = parsed.get("session_time")
        if st is None:
            st = 0.0
        return [(_OP_SETUP_ADJUST, (
            int(uid), vid, lap, float(st),
            mfd.get("brake_bias"),
            mfd.get("on_throttle_diff"),
            mfd.get("front_wing"),
            mfd.get("next_front_wing"),
            mfd.get("off_throttle_diff"),
            mfd.get("rear_wing"),
        ))]

    def _should_skip_high_rate(self, op_type: str, frame_id: Optional[int]) -> bool:
        if op_type not in _HIGH_RATE_TABLES:
            return False
        if self._write_every_n <= 1:
            return False
        if frame_id is None:
            return False
        return (int(frame_id) % self._write_every_n) != 0

    def _flush(self, conn: Any, batches: Dict[str, List[tuple]]) -> bool:
        """Execute all pending operations in a single transaction."""
        ok = True
        try:
            with conn.cursor() as cur:
                # ── Step 1: ensure sessions exist (FK guard for hypertable INSERTs) ──
                # Collect every session_uid touched in this batch.
                session_uids: Set[int] = set()
                for op in (
                    _OP_DRIVER_INPUT, _OP_TYRE_STATE, _OP_STRATEGY_STATE,
                    _OP_RACE_STATE, _OP_CAR_MOTION, _OP_CAR_DAMAGE,
                    _OP_SESSION_CONDITION, _OP_SESSION_EVENT,
                ):
                    for row in batches.get(op, []):
                        if row[0] is not None:
                            session_uids.add(int(row[0]))
                for row in batches.get(_OP_PARTICIPANT_UPSERT, []):
                    if row[0] is not None:
                        session_uids.add(int(row[0]))
                for row in batches.get(_OP_CAR_SETUP_UPSERT, []):
                    if row[0] is not None:
                        session_uids.add(int(row[0]))
                for row in batches.get(_OP_SETUP_ADJUST, []):
                    if row[0] is not None:
                        session_uids.add(int(row[0]))

                # Remove session_uids that already have a full upsert in this batch.
                upserted = {int(r[0]) for r in batches.get(_OP_SESSION_UPSERT, []) if r[0]}
                ensure_only = session_uids - upserted
                if ensure_only:
                    cur.executemany(_SQL_SESSION_ENSURE, [(uid,) for uid in ensure_only])

                # ── Step 2: track upserts ─────────────────────────────────────────
                rows = batches.get(_OP_TRACK_UPSERT, [])
                if rows:
                    cur.executemany(_SQL_TRACK_UPSERT, rows)

                # ── Step 3: full session upserts ──────────────────────────────────
                rows = batches.get(_OP_SESSION_UPSERT, [])
                if rows:
                    cur.executemany(_SQL_SESSION_UPSERT, rows)

                # ── Step 4: driver / team / participant upserts ───────────────────
                rows = batches.get(_OP_DRIVER_UPSERT, [])
                if rows:
                    cur.executemany(_SQL_DRIVER_UPSERT, rows)

                rows = batches.get(_OP_TEAM_UPSERT, [])
                if rows:
                    cur.executemany(_SQL_TEAM_UPSERT, rows)

                rows = batches.get(_OP_PARTICIPANT_UPSERT, [])
                if rows:
                    cur.executemany(_SQL_PARTICIPANT_UPSERT, rows)

                rows = batches.get(_OP_CAR_SETUP_UPSERT, [])
                if rows:
                    cur.executemany(_SQL_CAR_SETUP_UPSERT, rows)

                rows = batches.get(_OP_SETUP_ADJUST, [])
                if rows:
                    cur.executemany(_SQL_SETUP_ADJUST_UPSERT, rows)

                # ── Step 5: time-series INSERTs ───────────────────────────────────
                for op, sql in (
                    (_OP_SESSION_CONDITION, _SQL_SESSION_CONDITION),
                    (_OP_DRIVER_INPUT,      _SQL_DRIVER_INPUT),
                    (_OP_TYRE_STATE,        _SQL_TYRE_STATE),
                    (_OP_STRATEGY_STATE,    _SQL_STRATEGY_STATE),
                    (_OP_RACE_STATE,        _SQL_RACE_STATE),
                    (_OP_CAR_MOTION,        _SQL_CAR_MOTION),
                    (_OP_CAR_DAMAGE,        _SQL_CAR_DAMAGE),
                    (_OP_SESSION_EVENT,     _SQL_SESSION_EVENT),
                ):
                    rows = batches.get(op, [])
                    if rows:
                        cur.executemany(sql, rows)

            conn.commit()
        except Exception:
            conn.rollback()
            ok = False
            logger.exception("PostgreSQL flush failed")
        return ok

    def _run_worker(self) -> None:
        import time as time_mod

        from telemetry.pg_pool import get_pool

        all_op_types = [
            _OP_DRIVER_INPUT, _OP_TYRE_STATE, _OP_STRATEGY_STATE,
            _OP_RACE_STATE, _OP_CAR_MOTION, _OP_CAR_DAMAGE,
            _OP_SESSION_CONDITION, _OP_SESSION_EVENT,
            _OP_SESSION_UPSERT, _OP_TRACK_UPSERT,
            _OP_DRIVER_UPSERT, _OP_TEAM_UPSERT, _OP_PARTICIPANT_UPSERT,
            _OP_CAR_SETUP_UPSERT, _OP_SETUP_ADJUST,
        ]
        batches: Dict[str, List[tuple]] = {t: [] for t in all_op_types}
        next_flush = time_mod.monotonic() + self._batch_ms / 1000.0

        def try_flush() -> None:
            # Flush each op_type independently so a failure in one table
            # (e.g. a bad driver_input row) does not roll back other tables
            # (e.g. car_damage or tyre_state).
            any_pending = False
            for k in all_op_types:
                if not batches[k]:
                    continue
                any_pending = True
                sub = {k: list(batches[k])}
                try:
                    pool = get_pool()
                    with pool.connection() as conn:
                        self._flush(conn, sub)
                except Exception:
                    logger.exception("Could not flush %s to PostgreSQL", k)
                batches[k].clear()
            if not any_pending:
                return

        while True:
            wait = next_flush - time_mod.monotonic()
            timeout = min(0.25, max(0.02, wait)) if wait > 0 else 0.25

            try:
                item = self._queue.get(timeout=timeout)
            except queue.Empty:
                item = _SKIP
            else:
                if item is None:
                    break

            if isinstance(item, dict):
                fid_raw = item.get("frame_identifier")
                fid = int(fid_raw) if fid_raw is not None else None

                for op_type, row in parsed_to_pg_ops(item):
                    if self._should_skip_high_rate(op_type, fid):
                        continue
                    batches[op_type].append(row)
                    # Per-table batch-size flush
                    if len(batches[op_type]) >= self._batch_rows:
                        sub = {op_type: list(batches[op_type])}
                        try:
                            pool = get_pool()
                            with pool.connection() as conn:
                                self._flush(conn, sub)
                        except Exception:
                            logger.exception("Mid-batch flush failed for %s", op_type)
                        batches[op_type].clear()
                for op_type, row in self.setup_adjust_ops(item):
                    batches[op_type].append(row)
                    if len(batches[op_type]) >= self._batch_rows:
                        sub = {op_type: list(batches[op_type])}
                        try:
                            pool = get_pool()
                            with pool.connection() as conn:
                                self._flush(conn, sub)
                        except Exception:
                            logger.exception("Mid-batch flush failed for %s", op_type)
                        batches[op_type].clear()

            now = time_mod.monotonic()
            if now >= next_flush:
                try_flush()
                next_flush = now + self._batch_ms / 1000.0

        # Final drain
        try_flush()


def create_pg_sink_from_env() -> Optional[TelemetryPgSink]:
    sink = TelemetryPgSink.from_env()
    if sink:
        sink.start()
    return sink
