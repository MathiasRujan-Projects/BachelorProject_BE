"""
Manual DB test rows (UI): insert one dummy row per telemetry table,
identifiable by TEST_SESSION_UID.  Updated for the new PostgreSQL schema.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Tuple

# PostgreSQL BIGINT max is 9_223_372_036_854_775_807 (signed int64).
# The original MySQL value exceeded that; this value stays safely below the limit
# while remaining unlikely to collide with real F1 game session UIDs.
TEST_SESSION_UID = 9_001_316_388_671_140_904
# Dedicated catalog row so the UI test never collides with a real circuit slug
# (uq_track_slug). Track 27 is Imola in the game; slug "monza" is the real Monza.
TEST_TRACK_ID = 32767
TEST_TRACK_SLUG = "ui-test-track"


def insert_test_rows() -> Tuple[bool, str, List[str]]:
    """
    Insert one representative row per table (ordered to satisfy FK constraints).
    Returns (ok, message, list_of_table_names_inserted).
    """
    from telemetry.pg_pool import get_pool

    su = TEST_SESSION_UID
    st = 12345.678
    fid = 424242
    vid = 0
    inserted: List[str] = []

    try:
        with get_pool().connection() as conn:
            with conn.cursor() as cur:

                # ── Layer 1: reference entities ──────────────────────────────
                cur.execute(
                    "INSERT INTO track (track_id, name, slug, length_m)"
                    " VALUES (%s, %s, %s, %s)"
                    " ON CONFLICT (track_id) DO NOTHING",
                    (TEST_TRACK_ID, "UI Test Track", TEST_TRACK_SLUG, 5793),
                )
                inserted.append("track")

                cur.execute(
                    "INSERT INTO team (team_id, name) VALUES (%s, %s)"
                    " ON CONFLICT (team_id) DO NOTHING",
                    (1, "Test Team"),
                )
                inserted.append("team")

                cur.execute(
                    "INSERT INTO driver (driver_id, name, nationality) VALUES (%s, %s, %s)"
                    " ON CONFLICT (driver_id) DO UPDATE SET name = EXCLUDED.name",
                    (20, "Test Driver (UI seed)", 21),
                )
                inserted.append("driver")

                # ── Layer 2: session entities ─────────────────────────────────
                cur.execute(
                    "INSERT INTO session"
                    " (session_uid, track_id, session_type, total_laps_configured,"
                    "  first_seen_at, last_seen_at, first_session_time, last_session_time)"
                    " VALUES (%s, %s, %s, %s, now(), now(), %s, %s)"
                    " ON CONFLICT (session_uid) DO NOTHING",
                    (su, TEST_TRACK_ID, 10, 63, st, st),
                )
                inserted.append("session")

                cur.execute(
                    "INSERT INTO session_participant"
                    " (session_uid, vehicle_idx, driver_id, team_id, race_number,"
                    "  display_name, ai_controlled, first_seen_at, last_updated_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, now(), now())"
                    " ON CONFLICT (session_uid, vehicle_idx) DO NOTHING",
                    (su, vid, 20, 1, 99, "Test Driver (UI seed)", False),
                )
                inserted.append("session_participant")

                cur.execute(
                    "INSERT INTO car_setup"
                    " (session_uid, vehicle_idx,"
                    "  front_wing, rear_wing, on_throttle_diff, off_throttle_diff,"
                    "  front_camber, rear_camber, front_toe, rear_toe,"
                    "  front_suspension, rear_suspension, front_anti_roll_bar, rear_anti_roll_bar,"
                    "  front_ride_height, rear_ride_height, brake_pressure, brake_bias, engine_braking,"
                    "  tyre_pressure_fl, tyre_pressure_fr, tyre_pressure_rl, tyre_pressure_rr,"
                    "  ballast, fuel_load)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
                    "  %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (session_uid, vehicle_idx) DO NOTHING",
                    (su, vid,
                     8, 9, 65, 50,
                     -3.0, -1.5, 0.05, 0.12,
                     8, 8, 5, 6,
                     4, 5, 95, 54, 80,
                     23.2, 23.2, 22.8, 22.8,
                     0, 110.0),
                )
                inserted.append("car_setup")

                cur.execute(
                    "INSERT INTO setup_adjust"
                    " (session_uid, vehicle_idx, lap_number, session_time,"
                    "  brake_bias, on_throttle_diff, front_wing, next_front_wing,"
                    "  off_throttle_diff, rear_wing)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (session_uid, vehicle_idx, lap_number) DO NOTHING",
                    (su, vid, 12, st, 54, 65, 8, 7.0, 50, 9),
                )
                inserted.append("setup_adjust")

                # ── Layer 3: time-series hypertables ─────────────────────────
                cur.execute(
                    "INSERT INTO session_condition"
                    " (session_uid, session_time, frame_id, weather,"
                    "  track_temperature, air_temperature,"
                    "  session_time_left, session_duration, safety_car_status)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (su, st, fid, 0, 42, 24, 3600, 7200, 0),
                )
                inserted.append("session_condition")

                cur.execute(
                    "INSERT INTO driver_input"
                    " (session_uid, vehicle_idx, session_time, frame_id,"
                    "  speed, throttle, brake, steer, clutch, gear, engine_rpm, drs, suggested_gear)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (su, vid, st, fid, 315, 0.88, 0.0, -0.12, 0, 7, 11800, 1, 8),
                )
                inserted.append("driver_input")

                cur.execute(
                    "INSERT INTO tyre_state"
                    " (session_uid, vehicle_idx, session_time, frame_id,"
                    "  tyre_wear_fl, tyre_wear_fr, tyre_wear_rl, tyre_wear_rr,"
                    "  tyre_temp_surface_fl, tyre_temp_surface_fr,"
                    "  tyre_temp_surface_rl, tyre_temp_surface_rr,"
                    "  tyre_temp_inner_fl, tyre_temp_inner_fr,"
                    "  tyre_temp_inner_rl, tyre_temp_inner_rr,"
                    "  tyre_pressure_fl, tyre_pressure_fr, tyre_pressure_rl, tyre_pressure_rr,"
                    "  tyre_age_laps, tyre_compound_actual, tyre_compound_visual)"
                    " VALUES (%s, %s, %s, %s,"
                    "  %s, %s, %s, %s, %s, %s, %s, %s,"
                    "  %s, %s, %s, %s, %s, %s, %s, %s,"
                    "  %s, %s, %s)",
                    (su, vid, st, fid,
                     12.3, 11.8, 10.1, 10.5,
                     92, 91, 88, 89,
                     78, 77, 75, 76,
                     23.5, 23.4, 22.9, 23.0,
                     4, 19, 17),
                )
                inserted.append("tyre_state")

                cur.execute(
                    "INSERT INTO strategy_state"
                    " (session_uid, vehicle_idx, session_time, frame_id,"
                    "  fuel_in_tank, fuel_capacity, fuel_remaining_laps, fuel_mix,"
                    "  ers_energy, ers_deploy_mode,"
                    "  ers_harvested_mguk, ers_harvested_mguh, ers_deployed_this_lap)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (su, vid, st, fid,
                     45.5, 110.0, 12.3, 1,
                     2_500_000.0, 2,
                     150_000.0, 80_000.0, 200_000.0),
                )
                inserted.append("strategy_state")

                cur.execute(
                    "INSERT INTO race_state"
                    " (session_uid, vehicle_idx, session_time, frame_id,"
                    "  lap_number, lap_distance, total_distance,"
                    "  current_lap_time, last_lap_time,"
                    "  sector, position,"
                    "  delta_to_car_in_front, delta_to_leader,"
                    "  pit_status, num_pit_stops,"
                    "  penalties, warnings, result_status, driver_status)"
                    " VALUES (%s, %s, %s, %s,"
                    "  %s, %s, %s, %s, %s,"
                    "  %s, %s, %s, %s,"
                    "  %s, %s, %s, %s, %s, %s)",
                    (su, vid, st, fid,
                     12, 1234.5, 45678.9,
                     98543, 97210,
                     2, 3,
                     850, 3200,
                     0, 1,
                     0, 1, 2, 4),
                )
                inserted.append("race_state")

                cur.execute(
                    "INSERT INTO car_motion"
                    " (session_uid, vehicle_idx, session_time, frame_id,"
                    "  pos_x, pos_y, pos_z, vel_x, vel_y, vel_z,"
                    "  g_force_lat, g_force_long, g_force_vert, yaw, pitch, roll)"
                    " VALUES (%s, %s, %s, %s,"
                    "  %s, %s, %s, %s, %s, %s,"
                    "  %s, %s, %s, %s, %s, %s)",
                    (su, vid, st, fid,
                     120.5, 2.1, -340.2,
                     65.0, 0.2, -12.0,
                     2.3, -1.1, 0.05,
                     0.55, 0.02, -0.01),
                )
                inserted.append("car_motion")

                cur.execute(
                    "INSERT INTO car_damage"
                    " (session_uid, vehicle_idx, session_time, frame_id,"
                    "  tyre_damage_fl, tyre_damage_fr, tyre_damage_rl, tyre_damage_rr,"
                    "  front_wing_damage, rear_wing_damage, floor_damage,"
                    "  diffuser_damage, sidepod_damage, engine_damage, gearbox_damage)"
                    " VALUES (%s, %s, %s, %s,"
                    "  %s, %s, %s, %s,"
                    "  %s, %s, %s, %s, %s, %s, %s)",
                    (su, vid, st, fid,
                     2, 1, 0, 0,
                     5, 0, 0, 0, 0, 0, 0),
                )
                inserted.append("car_damage")

                cur.execute(
                    "INSERT INTO session_event"
                    " (session_uid, vehicle_idx, other_vehicle_idx,"
                    "  session_time, frame_id, lap_number, event_type, event_details)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)",
                    (su, 0, 5, st, fid, 12, "FTLP",
                     json.dumps({"test_seed": True, "lap_time_s": 97.21})),
                )
                inserted.append("session_event")

            conn.commit()

    except Exception as exc:
        return False, f"Insert failed: {exc}", inserted

    return True, f"Inserted {len(inserted)} rows (session_uid={su})", inserted


def delete_test_rows() -> Tuple[bool, str, Dict[str, int]]:
    """
    Delete all rows belonging to TEST_SESSION_UID.
    FK ON DELETE CASCADE from `session` handles all child tables automatically;
    track/driver/team are left in place (they may belong to real sessions too).
    """
    from telemetry.pg_pool import get_pool

    counts: Dict[str, int] = {}
    try:
        with get_pool().connection() as conn:
            with conn.cursor() as cur:
                # Cascading delete: removes session_participant, all hypertable rows, etc.
                cur.execute(
                    "DELETE FROM session WHERE session_uid = %s",
                    (TEST_SESSION_UID,),
                )
                counts["session (cascade)"] = cur.rowcount

                # Clean up reference rows that were created specifically for the test
                cur.execute("DELETE FROM driver WHERE driver_id = 20 AND name = 'Test Driver (UI seed)'")
                counts["driver"] = cur.rowcount

                cur.execute("DELETE FROM team WHERE team_id = 1 AND name = 'Test Team'")
                counts["team"] = cur.rowcount

                cur.execute(
                    "DELETE FROM track WHERE track_id = %s AND slug = %s",
                    (TEST_TRACK_ID, TEST_TRACK_SLUG),
                )
                counts["track"] = cur.rowcount

            conn.commit()
    except Exception as exc:
        return False, f"Delete failed: {exc}", counts

    total = sum(counts.values())
    return True, f"Removed {total} rows (session_uid={TEST_SESSION_UID})", counts
