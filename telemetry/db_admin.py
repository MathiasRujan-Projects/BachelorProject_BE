"""
Manual DB test rows (UI): insert one dummy row per table, identifiable by TEST_SESSION_UID.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Tuple

# Unlikely to collide with real F1 session_uid (uint64 from game).
TEST_SESSION_UID = 13_163_883_671_140_904_000


def _mysql_connect_kwargs() -> Dict[str, Any]:
    return {
        "host": os.getenv("F1_MYSQL_HOST", "127.0.0.1"),
        "port": int(os.getenv("F1_MYSQL_PORT", "3306")),
        "user": os.getenv("F1_MYSQL_USER", "root"),
        "password": os.getenv("F1_MYSQL_PASSWORD", ""),
        "database": os.getenv("F1_MYSQL_DATABASE", "f1_telemetry"),
        "charset": "utf8mb4",
    }


def insert_test_rows() -> Tuple[bool, str, List[str]]:
    """Returns (ok, message, list of table names inserted)."""
    try:
        import pymysql
    except ImportError:
        return False, "pymysql non installato", []

    cfg = _mysql_connect_kwargs()

    inserted: List[str] = []
    su = TEST_SESSION_UID
    st = 12345.678
    fid = 424242
    vid = 0

    rows: List[Tuple[str, str, Dict[str, Any]]] = [
        (
            "driver_inputs",
            (
                "INSERT INTO driver_inputs (session_uid, session_time, frame_id, vehicle_idx, speed, throttle, "
                "brake, steer, clutch, gear, engine_rpm, drs, suggested_gear) VALUES "
                "(%(session_uid)s, %(session_time)s, %(frame_id)s, %(vehicle_idx)s, %(speed)s, %(throttle)s, "
                "%(brake)s, %(steer)s, %(clutch)s, %(gear)s, %(engine_rpm)s, %(drs)s, %(suggested_gear)s)"
            ),
            {
                "session_uid": su,
                "session_time": st,
                "frame_id": fid,
                "vehicle_idx": vid,
                "speed": 315,
                "throttle": 0.88,
                "brake": 0.0,
                "steer": -0.12,
                "clutch": 0,
                "gear": 7,
                "engine_rpm": 11800,
                "drs": 1,
                "suggested_gear": 8,
            },
        ),
        (
            "tyre_data",
            (
                "INSERT INTO tyre_data (session_uid, session_time, frame_id, vehicle_idx, tyre_wear_fl, tyre_wear_fr, "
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
            {
                "session_uid": su,
                "session_time": st,
                "frame_id": fid,
                "vehicle_idx": vid,
                "tyre_wear_fl": 12.3,
                "tyre_wear_fr": 11.8,
                "tyre_wear_rl": 10.1,
                "tyre_wear_rr": 10.5,
                "tyre_temp_surface_fl": 92,
                "tyre_temp_surface_fr": 91,
                "tyre_temp_surface_rl": 88,
                "tyre_temp_surface_rr": 89,
                "tyre_temp_inner_fl": 78,
                "tyre_temp_inner_fr": 77,
                "tyre_temp_inner_rl": 75,
                "tyre_temp_inner_rr": 76,
                "tyre_pressure_fl": 23.5,
                "tyre_pressure_fr": 23.4,
                "tyre_pressure_rl": 22.9,
                "tyre_pressure_rr": 23.0,
                "tyre_age_laps": 4,
                "tyre_compound_actual": 19,
                "tyre_compound_visual": 17,
            },
        ),
        (
            "strategy_data",
            (
                "INSERT INTO strategy_data (session_uid, session_time, frame_id, vehicle_idx, fuel_in_tank, "
                "fuel_capacity, fuel_remaining_laps, fuel_mix, ers_energy, ers_deploy_mode, ers_harvested_mguk, "
                "ers_harvested_mguh, ers_deployed_this_lap) VALUES (%(session_uid)s, %(session_time)s, %(frame_id)s, "
                "%(vehicle_idx)s, %(fuel_in_tank)s, %(fuel_capacity)s, %(fuel_remaining_laps)s, %(fuel_mix)s, "
                "%(ers_energy)s, %(ers_deploy_mode)s, %(ers_harvested_mguk)s, %(ers_harvested_mguh)s, "
                "%(ers_deployed_this_lap)s)"
            ),
            {
                "session_uid": su,
                "session_time": st,
                "frame_id": fid,
                "vehicle_idx": vid,
                "fuel_in_tank": 45.5,
                "fuel_capacity": 110.0,
                "fuel_remaining_laps": 12.3,
                "fuel_mix": 1,
                "ers_energy": 2_500_000.0,
                "ers_deploy_mode": 2,
                "ers_harvested_mguk": 150_000.0,
                "ers_harvested_mguh": 80_000.0,
                "ers_deployed_this_lap": 200_000.0,
            },
        ),
        (
            "race_state",
            (
                "INSERT INTO race_state (session_uid, session_time, frame_id, vehicle_idx, lap_number, lap_distance, "
                "total_distance, current_lap_time, last_lap_time, sector, position, delta_to_car_in_front, "
                "delta_to_leader, pit_status, num_pit_stops, penalties, warnings, result_status, driver_status) "
                "VALUES (%(session_uid)s, %(session_time)s, %(frame_id)s, %(vehicle_idx)s, %(lap_number)s, "
                "%(lap_distance)s, %(total_distance)s, %(current_lap_time)s, %(last_lap_time)s, %(sector)s, "
                "%(position)s, %(delta_to_car_in_front)s, %(delta_to_leader)s, %(pit_status)s, %(num_pit_stops)s, "
                "%(penalties)s, %(warnings)s, %(result_status)s, %(driver_status)s)"
            ),
            {
                "session_uid": su,
                "session_time": st,
                "frame_id": fid,
                "vehicle_idx": vid,
                "lap_number": 12,
                "lap_distance": 1234.5,
                "total_distance": 45678.9,
                "current_lap_time": 98543,
                "last_lap_time": 97210,
                "sector": 2,
                "position": 3,
                "delta_to_car_in_front": 850,
                "delta_to_leader": 3200,
                "pit_status": 0,
                "num_pit_stops": 1,
                "penalties": 0,
                "warnings": 1,
                "result_status": 2,
                "driver_status": 4,
            },
        ),
        (
            "car_motion",
            (
                "INSERT INTO car_motion (session_uid, session_time, frame_id, vehicle_idx, pos_x, pos_y, pos_z, vel_x, "
                "vel_y, vel_z, g_force_lat, g_force_long, g_force_vert, yaw, pitch, roll) VALUES (%(session_uid)s, "
                "%(session_time)s, %(frame_id)s, %(vehicle_idx)s, %(pos_x)s, %(pos_y)s, %(pos_z)s, %(vel_x)s, "
                "%(vel_y)s, %(vel_z)s, %(g_force_lat)s, %(g_force_long)s, %(g_force_vert)s, %(yaw)s, %(pitch)s, "
                "%(roll)s)"
            ),
            {
                "session_uid": su,
                "session_time": st,
                "frame_id": fid,
                "vehicle_idx": vid,
                "pos_x": 120.5,
                "pos_y": 2.1,
                "pos_z": -340.2,
                "vel_x": 65.0,
                "vel_y": 0.2,
                "vel_z": -12.0,
                "g_force_lat": 2.3,
                "g_force_long": -1.1,
                "g_force_vert": 0.05,
                "yaw": 0.55,
                "pitch": 0.02,
                "roll": -0.01,
            },
        ),
        (
            "session_data",
            (
                "INSERT INTO session_data (session_uid, session_time, frame_id, track_id, track_length, total_laps, "
                "weather, track_temperature, air_temperature, session_type, session_time_left, session_duration, "
                "safety_car_status) VALUES (%(session_uid)s, %(session_time)s, %(frame_id)s, %(track_id)s, "
                "%(track_length)s, %(total_laps)s, %(weather)s, %(track_temperature)s, %(air_temperature)s, "
                "%(session_type)s, %(session_time_left)s, %(session_duration)s, %(safety_car_status)s)"
            ),
            {
                "session_uid": su,
                "session_time": st,
                "frame_id": fid,
                "track_id": 27,
                "track_length": 4909,
                "total_laps": 63,
                "weather": 0,
                "track_temperature": 42,
                "air_temperature": 24,
                "session_type": 10,
                "session_time_left": 3600,
                "session_duration": 7200,
                "safety_car_status": 0,
            },
        ),
        (
            "events",
            (
                "INSERT INTO events (session_uid, session_time, frame_id, vehicle_idx, other_vehicle_idx, lap_number, "
                "event_type, event_details) VALUES (%(session_uid)s, %(session_time)s, %(frame_id)s, %(vehicle_idx)s, "
                "%(other_vehicle_idx)s, %(lap_number)s, %(event_type)s, CAST(%(event_details)s AS JSON))"
            ),
            {
                "session_uid": su,
                "session_time": st,
                "frame_id": fid,
                "vehicle_idx": 0,
                "other_vehicle_idx": 5,
                "lap_number": 12,
                "event_type": "FTLP",
                "event_details": json.dumps({"test_seed": True, "lap_time_s": 97.21}),
            },
        ),
        (
            "car_damage",
            (
                "INSERT INTO car_damage (session_uid, session_time, frame_id, vehicle_idx, tyre_damage_fl, "
                "tyre_damage_fr, tyre_damage_rl, tyre_damage_rr, front_wing_damage, rear_wing_damage, floor_damage, "
                "diffuser_damage, sidepod_damage, engine_damage, gearbox_damage) VALUES (%(session_uid)s, "
                "%(session_time)s, %(frame_id)s, %(vehicle_idx)s, %(tyre_damage_fl)s, %(tyre_damage_fr)s, "
                "%(tyre_damage_rl)s, %(tyre_damage_rr)s, %(front_wing_damage)s, %(rear_wing_damage)s, "
                "%(floor_damage)s, %(diffuser_damage)s, %(sidepod_damage)s, %(engine_damage)s, %(gearbox_damage)s)"
            ),
            {
                "session_uid": su,
                "session_time": st,
                "frame_id": fid,
                "vehicle_idx": vid,
                "tyre_damage_fl": 2,
                "tyre_damage_fr": 1,
                "tyre_damage_rl": 0,
                "tyre_damage_rr": 0,
                "front_wing_damage": 5,
                "rear_wing_damage": 0,
                "floor_damage": 0,
                "diffuser_damage": 0,
                "sidepod_damage": 0,
                "engine_damage": 0,
                "gearbox_damage": 0,
            },
        ),
        (
            "participants",
            (
                "REPLACE INTO participants (session_uid, vehicle_idx, driver_id, name, team_id, race_number, "
                "nationality, ai_controlled) VALUES (%(session_uid)s, %(vehicle_idx)s, %(driver_id)s, %(name)s, "
                "%(team_id)s, %(race_number)s, %(nationality)s, %(ai_controlled)s)"
            ),
            {
                "session_uid": su,
                "vehicle_idx": vid,
                "driver_id": 20,
                "name": "Test Driver (UI seed)",
                "team_id": 1,
                "race_number": 99,
                "nationality": 21,
                "ai_controlled": 0,
            },
        ),
    ]

    conn = pymysql.connect(**cfg)
    try:
        cur = conn.cursor()
        for name, sql, params in rows:
            cur.execute(sql, params)
            inserted.append(name)
        conn.commit()
        cur.close()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return True, f"Inserite {len(inserted)} righe (session_uid={su})", inserted


def delete_test_rows() -> Tuple[bool, str, Dict[str, int]]:
    """Delete all rows with TEST_SESSION_UID. Returns counts per table."""
    import pymysql

    cfg = _mysql_connect_kwargs()
    tables = [
        "driver_inputs",
        "tyre_data",
        "strategy_data",
        "race_state",
        "car_motion",
        "session_data",
        "events",
        "car_damage",
        "participants",
    ]
    counts: Dict[str, int] = {}
    conn = pymysql.connect(**cfg)
    try:
        cur = conn.cursor()
        for t in tables:
            cur.execute(f"DELETE FROM {t} WHERE session_uid = %s", (TEST_SESSION_UID,))
            counts[t] = int(cur.rowcount)
        conn.commit()
        cur.close()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    total = sum(counts.values())
    return True, f"Rimosse {total} righe (session_uid={TEST_SESSION_UID})", counts
