"""
End-to-end validation of the PostgreSQL migration.

Simulates F1 2026 binary UDP packets → parser → pg_sink → TimescaleDB,
then verifies every table, the WebSocket payload, analytics endpoints,
deduplication, and measures flush latency.

Usage:
    python validate_e2e.py
"""
from __future__ import annotations

import json
import struct
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

# Force UTF-8 on Windows consoles that default to cp1252
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
VALIDATION_SESSION_UID = 7_654_321_123_456_789  # safely < BIGINT max
PLAYER_CAR_INDEX = 0
FRAME_BASE = 1000  # starting frame_id for the burst
SESSION_TIME_BASE = 5000.0  # seconds into the session
BURST_SIZE = 100  # number of frame-steps to simulate

# ---------------------------------------------------------------------------
# Parser constants (must match parser.py)
# ---------------------------------------------------------------------------
PACKET_FORMAT_2026 = 2026
PACKET_HEADER_SIZE = 29
HEADER_FORMAT = "<HBBBBBQfIIBB"

PACKET_ID_MOTION = 0
PACKET_ID_SESSION = 1
PACKET_ID_LAP_DATA = 2
PACKET_ID_EVENT = 3
PACKET_ID_PARTICIPANTS = 4
PACKET_ID_CAR_SETUP = 5
PACKET_ID_CAR_TELEMETRY = 6
PACKET_ID_CAR_STATUS = 7
PACKET_ID_CAR_DAMAGE = 10

MAX_CARS_2026 = 24
PARTICIPANT_NAME_LEN = 32

# Layout 2026 sizes
CAR_MOTION_SIZE = 54
CAR_TELEMETRY_SIZE = 59
LAP_DATA_SIZE = 57
CAR_STATUS_SIZE = 59
CAR_DAMAGE_SIZE = 46
CAR_SETUP_SIZE = 50
PARTICIPANT_SIZE = 60
CAR_TELEMETRY_2_CAR_SIZE = 10

# ---------------------------------------------------------------------------
# Packet builder helpers
# ---------------------------------------------------------------------------

def _make_header(packet_id: int, session_uid: int, session_time: float,
                 frame_id: int, player_car_index: int, size: int) -> bytearray:
    buf = bytearray(size)
    struct.pack_into(
        HEADER_FORMAT, buf, 0,
        PACKET_FORMAT_2026,  # packet_format
        4,                   # game_major_version
        0,                   # game_minor_version
        1,                   # packet_version
        0,                   # unused
        packet_id,
        session_uid,
        session_time,
        frame_id,
        frame_id,            # overall_frame_identifier
        player_car_index,
        255,                 # secondary_player_car_index
    )
    return buf


def build_session_packet(session_uid: int, session_time: float,
                         frame_id: int) -> bytes:
    """PACKET_ID_SESSION=1 — populates session_condition + session + track."""
    # safety_car is at h+19+(21*5) = 29+124 = 153; need at least 154 bytes
    size = 300
    buf = _make_header(PACKET_ID_SESSION, session_uid, session_time, frame_id, PLAYER_CAR_INDEX, size)
    h = PACKET_HEADER_SIZE
    buf[h + 0]  = 0                                     # weather: Clear
    struct.pack_into("<b", buf, h + 1, 42)              # track_temperature
    struct.pack_into("<b", buf, h + 2, 24)              # air_temperature
    buf[h + 3]  = 58                                    # total_laps
    struct.pack_into("<H", buf, h + 4, 5303)            # track_length (Spa: 7004m, use Monza-ish)
    buf[h + 6]  = 10                                    # session_type: Race
    struct.pack_into("<b", buf, h + 7, 10)              # track_id: Spa
    struct.pack_into("<H", buf, h + 9,  3600)           # session_time_left
    struct.pack_into("<H", buf, h + 11, 7200)           # session_duration
    safety_car_offset = h + 19 + (21 * 5)
    buf[safety_car_offset] = 0                          # safety_car_status: None
    return bytes(buf)


def build_motion_packet(session_uid: int, session_time: float,
                        frame_id: int) -> bytes:
    """PACKET_ID_MOTION=0 — populates car_motion."""
    # F1 2026 motion_struct = "<6f6h3h3f" = 54 bytes per car
    size = PACKET_HEADER_SIZE + MAX_CARS_2026 * CAR_MOTION_SIZE
    buf = _make_header(PACKET_ID_MOTION, session_uid, session_time, frame_id, PLAYER_CAR_INDEX, size)
    for car_idx in range(MAX_CARS_2026):
        base = PACKET_HEADER_SIZE + car_idx * CAR_MOTION_SIZE
        # pos xyz, vel xyz (6 floats), fwd dir (6 h), g_lat/long/vert quantized (3 h), yaw/pitch/roll (3 f)
        if car_idx == PLAYER_CAR_INDEX:
            struct.pack_into("<6f", buf, base, 250.0, 1.5, -430.0,  # pos xyz
                             55.0, 0.1, -8.0)                        # vel xyz
            struct.pack_into("<6h", buf, base + 24, 0, 1000, 0, 1000, 0, 0)  # dir vecs
            struct.pack_into("<3h", buf, base + 36,
                             int(2.3 * 1000), int(-1.1 * 1000), int(0.05 * 1000))  # g quantized
            struct.pack_into("<3f", buf, base + 42, 0.55, 0.02, -0.01)  # yaw/pitch/roll
        else:
            # Fill other cars with dummy plausible positions
            struct.pack_into("<6f", buf, base,
                             float(car_idx * 30), 0.0, float(-car_idx * 20),
                             50.0, 0.0, -5.0)
            struct.pack_into("<6h", buf, base + 24, 0, 1000, 0, 1000, 0, 0)
            struct.pack_into("<3h", buf, base + 36, 1000, -500, 50)
            struct.pack_into("<3f", buf, base + 42, 0.5, 0.01, -0.005)
    return bytes(buf)


def build_car_telemetry_packet(session_uid: int, session_time: float,
                               frame_id: int) -> bytes:
    """PACKET_ID_CAR_TELEMETRY=6 — populates driver_input + tyre_data partial."""
    trailer = PACKET_HEADER_SIZE + MAX_CARS_2026 * CAR_TELEMETRY_SIZE
    size = trailer + 3
    buf = _make_header(PACKET_ID_CAR_TELEMETRY, session_uid, session_time, frame_id, PLAYER_CAR_INDEX, size)

    for car_idx in range(MAX_CARS_2026):
        car_offset = PACKET_HEADER_SIZE + car_idx * CAR_TELEMETRY_SIZE
        # speed(H), throttle(f), steer(f), brake(f)
        struct.pack_into("<Hfff", buf, car_offset, 285, 0.92, -0.08, 0.0)
        buf[car_offset + 14] = 0        # clutch
        struct.pack_into("<b", buf, car_offset + 15, 7)   # gear
        struct.pack_into("<H", buf, car_offset + 16, 11500)  # engine_rpm
        buf[car_offset + 18] = 1        # drs
        # brakes_temp (rl,rr,fl,fr) at offset 22
        struct.pack_into("<4H", buf, car_offset + 22, 320, 318, 315, 312)
        # tyres_surface (rl,rr,fl,fr) at offset 30
        struct.pack_into("<4B", buf, car_offset + 30, 88, 89, 91, 92)
        # tyres_inner (rl,rr,fl,fr) at offset 34
        struct.pack_into("<4B", buf, car_offset + 34, 75, 76, 78, 77)
        # engine_temp at offset 38 (F1 2026 = single byte)
        buf[car_offset + 38] = 95
        # tyre_pressure at tyre_pressure_offset=39 (4f)
        struct.pack_into("<4f", buf, car_offset + 39, 22.9, 23.0, 23.4, 23.5)

    # suggested_gear at trailer+2
    struct.pack_into("<b", buf, trailer + 2, 8)
    return bytes(buf)


def build_car_status_packet(session_uid: int, session_time: float,
                            frame_id: int) -> bytes:
    """PACKET_ID_CAR_STATUS=7 — populates strategy_state + tyre_status."""
    size = PACKET_HEADER_SIZE + MAX_CARS_2026 * CAR_STATUS_SIZE
    buf = _make_header(PACKET_ID_CAR_STATUS, session_uid, session_time, frame_id, PLAYER_CAR_INDEX, size)

    car_offset = PACKET_HEADER_SIZE + PLAYER_CAR_INDEX * CAR_STATUS_SIZE
    buf[car_offset + 2] = 1                                        # fuel_mix
    buf[car_offset + 3] = 54                                       # front brake bias
    struct.pack_into("<f", buf, car_offset + 5, 48.5)              # fuel_in_tank
    struct.pack_into("<f", buf, car_offset + 9, 110.0)             # fuel_capacity
    struct.pack_into("<f", buf, car_offset + 13, 14.2)             # fuel_remaining_laps
    # compound_offset=25
    buf[car_offset + 25] = 19   # actual_compound
    buf[car_offset + 26] = 17   # visual_compound
    buf[car_offset + 27] = 3    # tyres_age_laps
    # vehicle_fia_flags at 28
    struct.pack_into("<b", buf, car_offset + 28, 0)
    # engine powers at 29, 33
    struct.pack_into("<f", buf, car_offset + 29, 580_000.0)
    struct.pack_into("<f", buf, car_offset + 33, 120_000.0)
    # ers_store at 37
    struct.pack_into("<f", buf, car_offset + 37, 2_800_000.0)
    # ers_deploy_mode at 41
    buf[car_offset + 41] = 2
    # ers_harvested_mguk at 42
    struct.pack_into("<f", buf, car_offset + 42, 180_000.0)
    # ers_harvested_mguh at 46
    struct.pack_into("<f", buf, car_offset + 46, 90_000.0)
    # ers_harvest_limit at 50 (F1 2026)
    struct.pack_into("<f", buf, car_offset + 50, 3_200_000.0)
    # ers_deployed at 54
    struct.pack_into("<f", buf, car_offset + 54, 210_000.0)
    return bytes(buf)


def build_lap_data_packet(session_uid: int, session_time: float,
                          frame_id: int, lap_num: int = 5) -> bytes:
    """PACKET_ID_LAP_DATA=2 — populates race_state."""
    size = PACKET_HEADER_SIZE + MAX_CARS_2026 * LAP_DATA_SIZE
    buf = _make_header(PACKET_ID_LAP_DATA, session_uid, session_time, frame_id, PLAYER_CAR_INDEX, size)

    for car_idx in range(MAX_CARS_2026):
        car_offset = PACKET_HEADER_SIZE + car_idx * LAP_DATA_SIZE
        struct.pack_into("<I", buf, car_offset + 0,  95_234)   # last_lap_ms
        struct.pack_into("<I", buf, car_offset + 4,  42_100)   # current_lap_ms
        # sector1: ms_part=28000, minutes=0
        struct.pack_into("<H", buf, car_offset + 8,  28_000)
        buf[car_offset + 10] = 0
        # sector2: ms_part=30000, minutes=0
        struct.pack_into("<H", buf, car_offset + 11, 30_000)
        buf[car_offset + 13] = 0
        # delta_front ms/min
        struct.pack_into("<H", buf, car_offset + 14, 1200)
        buf[car_offset + 16] = 0
        # delta_leader ms/min
        struct.pack_into("<H", buf, car_offset + 17, 4500)
        buf[car_offset + 19] = 0
        # lap_distance, total_distance
        struct.pack_into("<f", buf, car_offset + 20, 2800.0)
        struct.pack_into("<f", buf, car_offset + 24, 25_000.0)
        buf[car_offset + 32] = (car_idx + 1)    # position
        buf[car_offset + 33] = lap_num          # current_lap_num
        buf[car_offset + 34] = 0                # pit_status
        buf[car_offset + 35] = 1                # num_pit_stops
        buf[car_offset + 36] = 1                # sector (sector 2)
        buf[car_offset + 38] = 0                # penalties
        buf[car_offset + 39] = 0                # warnings
        buf[car_offset + 44] = 4                # driver_status
        buf[car_offset + 45] = 2                # result_status
        struct.pack_into("<f", buf, car_offset + 52, 315.5)  # speed_trap
    return bytes(buf)


def build_car_setup_packet(session_uid: int, session_time: float,
                           frame_id: int) -> bytes:
    """PACKET_ID_CAR_SETUP=5 — garage setup + next front wing trailer."""
    size = PACKET_HEADER_SIZE + MAX_CARS_2026 * CAR_SETUP_SIZE + 4
    buf = _make_header(PACKET_ID_CAR_SETUP, session_uid, session_time, frame_id, PLAYER_CAR_INDEX, size)
    car_offset = PACKET_HEADER_SIZE + PLAYER_CAR_INDEX * CAR_SETUP_SIZE
    struct.pack_into(
        "<BBBBffffBBBBBBBBBffffBf",
        buf,
        car_offset,
        8, 9, 65, 50,
        -3.0, -1.5, 0.05, 0.12,
        8, 8, 5, 6, 4, 5, 95, 54, 80,
        22.8, 22.8, 23.2, 23.2,
        0, 110.0,
    )
    next_off = PACKET_HEADER_SIZE + MAX_CARS_2026 * CAR_SETUP_SIZE
    struct.pack_into("<f", buf, next_off, 7.0)
    return bytes(buf)


def build_car_damage_packet(session_uid: int, session_time: float,
                            frame_id: int) -> bytes:
    """PACKET_ID_CAR_DAMAGE=10 — populates car_damage + tyre_wear_partial."""
    size = PACKET_HEADER_SIZE + MAX_CARS_2026 * CAR_DAMAGE_SIZE
    buf = _make_header(PACKET_ID_CAR_DAMAGE, session_uid, session_time, frame_id, PLAYER_CAR_INDEX, size)

    car_offset = PACKET_HEADER_SIZE + PLAYER_CAR_INDEX * CAR_DAMAGE_SIZE
    # tyre wear (rl, rr, fl, fr) floats at offset 0
    struct.pack_into("<4f", buf, car_offset + 0, 8.2, 8.5, 10.1, 10.4)
    # tyre damage bytes at offset 16
    struct.pack_into("<4B", buf, car_offset + 16, 0, 0, 1, 1)
    # wing / aero damage bytes
    buf[car_offset + 28] = 3    # front_left_wing
    buf[car_offset + 29] = 2    # front_right_wing
    buf[car_offset + 30] = 0    # rear_wing
    buf[car_offset + 31] = 0    # floor
    buf[car_offset + 32] = 0    # diffuser
    buf[car_offset + 33] = 0    # sidepod
    buf[car_offset + 34] = 0    # drs_fault
    buf[car_offset + 36] = 0    # gearbox
    buf[car_offset + 37] = 0    # engine
    return bytes(buf)


def build_event_packet(session_uid: int, session_time: float,
                       frame_id: int) -> bytes:
    """PACKET_ID_EVENT=3 — populates session_event (FTLP)."""
    size = PACKET_HEADER_SIZE + 4 + 12
    buf = _make_header(PACKET_ID_EVENT, session_uid, session_time, frame_id, PLAYER_CAR_INDEX, size)
    # event code at PACKET_HEADER_SIZE
    buf[PACKET_HEADER_SIZE:PACKET_HEADER_SIZE + 4] = b"FTLP"
    # details: vehicle_idx=0, lap_time=95.234 seconds
    details_off = PACKET_HEADER_SIZE + 4
    buf[details_off] = PLAYER_CAR_INDEX
    struct.pack_into("<f", buf, details_off + 1, 95.234)
    return bytes(buf)


def build_participants_packet(session_uid: int, session_time: float,
                              frame_id: int) -> bytes:
    """PACKET_ID_PARTICIPANTS=4 — populates driver + team + session_participant."""
    # F1 2026: participant_size=60, participant_wide_ids=True
    size = PACKET_HEADER_SIZE + 1 + MAX_CARS_2026 * PARTICIPANT_SIZE
    buf = _make_header(PACKET_ID_PARTICIPANTS, session_uid, session_time, frame_id, PLAYER_CAR_INDEX, size)
    buf[PACKET_HEADER_SIZE] = MAX_CARS_2026  # num_active
    for idx in range(MAX_CARS_2026):
        off = PACKET_HEADER_SIZE + 1 + idx * PARTICIPANT_SIZE
        buf[off + 0] = 0                                        # ai_controlled
        struct.pack_into("<H", buf, off + 1, idx + 1)           # driver_id (1-based)
        # bytes 3-4 padding
        struct.pack_into("<H", buf, off + 5, (idx % 10) + 1)   # team_id (1-10)
        # bytes 7-8 padding
        buf[off + 9]  = (idx + 1) % 100                        # race_number
        buf[off + 10] = 21                                      # nationality (British)
        # name at off+11, 32 bytes
        name_bytes = f"Driver_{idx:02d}".encode("utf-8")
        name_bytes = name_bytes[:PARTICIPANT_NAME_LEN]
        buf[off + 11 : off + 11 + len(name_bytes)] = name_bytes
    return bytes(buf)


# ---------------------------------------------------------------------------
# Validation runner
# ---------------------------------------------------------------------------

def _print(msg: str) -> None:
    print(msg, flush=True)


def _ok(label: str) -> None:
    print(f"  [PASS]  {label}", flush=True)


def _fail(label: str, detail: str = "") -> None:
    print(f"  [FAIL]  {label}" + (f": {detail}" if detail else ""), flush=True)


def _warn(label: str) -> None:
    print(f"  [WARN]  {label}", flush=True)


PASS = 0
FAIL = 0
WARNINGS: List[str] = []


def check(cond: bool, label: str, detail: str = "") -> bool:
    global PASS, FAIL
    if cond:
        _ok(label)
        PASS += 1
    else:
        _fail(label, detail)
        FAIL += 1
    return cond


def warn(msg: str) -> None:
    WARNINGS.append(msg)
    _warn(msg)


# ---------------------------------------------------------------------------
# Main validation
# ---------------------------------------------------------------------------

def run_validation() -> None:
    global PASS, FAIL

    _print("\n══════════════════════════════════════════════")
    _print("  Personal Track Engineer — E2E Validation")
    _print("══════════════════════════════════════════════\n")

    from dotenv import load_dotenv
    from pathlib import Path
    load_dotenv(Path(__file__).parent / ".env")

    # ── 1. Connection pool ──────────────────────────────────────────────────
    _print("❶  Connection Pool & Database")
    from telemetry.pg_pool import get_pool
    try:
        pool = get_pool()
        with pool.connection() as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT version()")
                ver = cur.fetchone()[0]
                check(True, f"Connected: {ver[:55]}")
                cur.execute(
                    "SELECT COUNT(*) FROM pg_tables WHERE schemaname=%s",
                    ("public",),
                )
                n = cur.fetchone()[0]
                check(n == 17, f"Table count = {n} (expected 17)")
                cur.execute(
                    "SELECT COUNT(*) FROM timescaledb_information.hypertables"
                )
                hn = cur.fetchone()[0]
                check(hn == 8, f"Hypertable count = {hn} (expected 8)")
    except Exception as exc:
        _fail("Pool init failed", str(exc))
        _print("\nFATAL: cannot connect to database. Aborting.\n")
        sys.exit(1)

    # ── 2. Pre-clean any leftover validation data ───────────────────────────
    _print("\n❷  Cleaning previous validation data")
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM session WHERE session_uid = %s", (VALIDATION_SESSION_UID,))
            n = cur.rowcount
        conn.commit()
    _ok(f"Cleaned {n} previous session row(s)")

    # ── 3. Parse F1 2026 binary packets ────────────────────────────────────
    _print("\n❸  Parsing F1 2026 binary packets")
    from telemetry.parser import parse_f1_packet

    st = SESSION_TIME_BASE
    fid = FRAME_BASE
    uid = VALIDATION_SESSION_UID

    raw_packets = {
        "session":        build_session_packet(uid, st, fid),
        "participants":   build_participants_packet(uid, st, fid),
        "motion":         build_motion_packet(uid, st, fid),
        "car_telemetry":  build_car_telemetry_packet(uid, st, fid),
        "car_status":     build_car_status_packet(uid, st, fid),
        "car_setup":      build_car_setup_packet(uid, st, fid),
        "lap_data":       build_lap_data_packet(uid, st, fid),
        "car_damage":     build_car_damage_packet(uid, st, fid),
        "event":          build_event_packet(uid, st, fid),
    }

    parsed_packets: Dict[str, Dict] = {}
    for name, raw in raw_packets.items():
        result = parse_f1_packet(raw)
        ok = result is not None
        check(ok, f"Parsed {name} packet ({len(raw)} bytes)")
        if ok:
            parsed_packets[name] = result

    # Verify specific fields from each parsed packet
    _print("")
    if "session" in parsed_packets:
        sd = parsed_packets["session"].get("session_data", {})
        check(sd.get("track_id") == 10, f"session.track_id = {sd.get('track_id')} (expected 10=Spa)")
        check(sd.get("weather") == 0,   f"session.weather = {sd.get('weather')} (expected 0=Clear)")
    if "motion" in parsed_packets:
        cm = parsed_packets["motion"].get("car_motion", {})
        check(abs(cm.get("pos_x", 0) - 250.0) < 0.01, f"car_motion.pos_x = {cm.get('pos_x'):.3f}")
        check(abs(cm.get("g_force_lat", 0) - 2.3) < 0.01, f"car_motion.g_force_lat = {cm.get('g_force_lat'):.4f}")
    if "car_telemetry" in parsed_packets:
        di = parsed_packets["car_telemetry"].get("driver_inputs", {})
        check(di.get("speed") == 285,   f"driver_inputs.speed = {di.get('speed')}")
        check(di.get("gear") == 7,      f"driver_inputs.gear = {di.get('gear')}")
        check(di.get("drs") == 1,       f"driver_inputs.drs = {di.get('drs')}")
    if "car_status" in parsed_packets:
        sd2 = parsed_packets["car_status"].get("strategy_data", {})
        check(sd2.get("ers_deploy_mode") == 2, f"strategy_data.ers_deploy_mode = {sd2.get('ers_deploy_mode')}")
        live = parsed_packets["car_status"].get("car_setup_live", {})
        check(live.get("brake_bias") == 54, f"car_setup_live.brake_bias = {live.get('brake_bias')}")
    if "car_setup" in parsed_packets:
        csu = parsed_packets["car_setup"].get("car_setup", {})
        check(csu.get("front_wing") == 8, f"car_setup.front_wing = {csu.get('front_wing')}")
        check(csu.get("on_throttle") == 65, f"car_setup.on_throttle = {csu.get('on_throttle')}")
        check(csu.get("brake_bias") == 54, f"car_setup.brake_bias = {csu.get('brake_bias')}")
        check(abs(float(csu.get("next_front_wing", 0)) - 7.0) < 0.01,
              f"car_setup.next_front_wing = {csu.get('next_front_wing')}")
    if "lap_data" in parsed_packets:
        rs = parsed_packets["lap_data"].get("race_state", {})
        check(rs.get("lap_number") == 5,     f"race_state.lap_number = {rs.get('lap_number')}")
        check(rs.get("last_lap_time") == 95_234, f"race_state.last_lap_time = {rs.get('last_lap_time')}")
    if "participants" in parsed_packets:
        parts = parsed_packets["participants"].get("participants", [])
        check(len(parts) == MAX_CARS_2026, f"participants count = {len(parts)}")
    if "event" in parsed_packets:
        ev = parsed_packets["event"].get("events", {})
        check(ev.get("event_type") == "FTLP", f"event.event_type = {ev.get('event_type')}")

    # ── 4. pg_sink ops mapping ──────────────────────────────────────────────
    _print("\n❹  pg_sink ops mapping (parsed → pg operations)")
    from telemetry.pg_sink import parsed_to_pg_ops, _OP_DRIVER_INPUT, _OP_TYRE_STATE
    from telemetry.pg_sink import _OP_STRATEGY_STATE, _OP_RACE_STATE, _OP_CAR_MOTION
    from telemetry.pg_sink import _OP_CAR_DAMAGE, _OP_SESSION_CONDITION, _OP_SESSION_EVENT
    from telemetry.pg_sink import _OP_SESSION_UPSERT, _OP_TRACK_UPSERT
    from telemetry.pg_sink import _OP_DRIVER_UPSERT, _OP_TEAM_UPSERT, _OP_PARTICIPANT_UPSERT
    from telemetry.pg_sink import _OP_CAR_SETUP_UPSERT, _OP_SETUP_ADJUST

    all_ops: List[Tuple[str, tuple]] = []
    for pkt_dict in parsed_packets.values():
        all_ops.extend(parsed_to_pg_ops(pkt_dict))

    from telemetry.pg_sink import TelemetryPgSink
    sink = TelemetryPgSink(enabled=True)
    for name in ("lap_data", "car_setup", "car_status"):
        pkt = parsed_packets.get(name)
        if pkt:
            all_ops.extend(sink.setup_adjust_ops(pkt))

    op_types = [op for op, _ in all_ops]
    op_counts = {t: op_types.count(t) for t in set(op_types)}

    expected_ops = [
        (_OP_SESSION_UPSERT,     "session_upsert"),
        (_OP_TRACK_UPSERT,       "track_upsert"),
        (_OP_SESSION_CONDITION,  "session_condition"),
        (_OP_DRIVER_INPUT,       "driver_input"),
        (_OP_TYRE_STATE,         "tyre_state"),
        (_OP_STRATEGY_STATE,     "strategy_state"),
        (_OP_RACE_STATE,         "race_state"),
        (_OP_CAR_MOTION,         "car_motion"),
        (_OP_CAR_DAMAGE,         "car_damage"),
        (_OP_SESSION_EVENT,      "session_event"),
        (_OP_DRIVER_UPSERT,      "driver_upsert"),
        (_OP_TEAM_UPSERT,        "team_upsert"),
        (_OP_PARTICIPANT_UPSERT, "participant_upsert"),
        (_OP_CAR_SETUP_UPSERT,   "car_setup_upsert"),
        (_OP_SETUP_ADJUST,       "setup_adjust"),
    ]
    for op_key, op_label in expected_ops:
        n = op_counts.get(op_key, 0)
        check(n > 0, f"{op_label}: {n} op(s) generated")

    # ── 5. Flush to database + measure latency ──────────────────────────────
    _print("\n❺  Database flush (single-frame)")

    # Build a batches dict exactly as the worker would
    all_op_types = [k for k, _ in expected_ops]
    batches: Dict[str, List[tuple]] = {t: [] for t in all_op_types}
    for op_type, row in all_ops:
        if op_type in batches:
            batches[op_type].append(row)

    flush_times: List[float] = []
    t0 = time.perf_counter()
    with pool.connection() as conn:
        ok_flush = sink._flush(conn, batches)
    single_flush_ms = (time.perf_counter() - t0) * 1000
    flush_times.append(single_flush_ms)
    check(ok_flush, f"Single-frame flush succeeded ({single_flush_ms:.1f} ms)")

    # ── 6. Verify every table received data ────────────────────────────────
    _print("\n❻  Table row verification")
    table_checks = [
        ("session",             "session_uid = %s"),
        ("track",               "track_id = 10"),
        ("session_condition",   "session_uid = %s"),
        ("driver_input",        "session_uid = %s"),
        ("tyre_state",          "session_uid = %s"),
        ("strategy_state",      "session_uid = %s"),
        ("race_state",          "session_uid = %s"),
        ("car_motion",          "session_uid = %s"),
        ("car_damage",          "session_uid = %s"),
        ("session_event",       "session_uid = %s"),
        ("session_participant", "session_uid = %s"),
        ("car_setup",           "session_uid = %s"),
        ("setup_adjust",        "session_uid = %s"),
        ("driver",              "driver_id > 0"),
        ("team",                "team_id > 0"),
    ]
    with pool.connection() as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            for table, where in table_checks:
                if "%s" in where:
                    cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}",
                                (VALIDATION_SESSION_UID,))
                else:
                    cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}")
                n = cur.fetchone()[0]
                check(n > 0, f"{table}: {n} row(s)")

    # ── 7. Deduplication test ───────────────────────────────────────────────
    _print("\n❼  Deduplication (frame replay)")
    sink2 = TelemetryPgSink(enabled=True)

    # Feed the same frame_id twice — second offer must be rejected
    same_parsed = {**parsed_packets.get("car_telemetry", {}), "frame_identifier": FRAME_BASE}
    same_parsed["session_uid"] = VALIDATION_SESSION_UID
    same_parsed["player_car_index"] = PLAYER_CAR_INDEX

    sink2.offer(same_parsed)     # 1st — accepted
    q_after_first = sink2._queue.qsize()
    sink2.offer(same_parsed)     # 2nd — same frame_id, must be dropped
    q_after_second = sink2._queue.qsize()
    check(q_after_second == q_after_first,
          f"Duplicate frame dropped (queue: {q_after_first} → {q_after_second})")

    # New frame_id must pass
    newer = {**same_parsed, "frame_identifier": FRAME_BASE + 1}
    sink2.offer(newer)
    q_after_new = sink2._queue.qsize()
    check(q_after_new == q_after_first + 1,
          f"Higher frame_id accepted (queue: {q_after_new})")
    sink2.stop()

    # ── 8. Burst simulation + latency measurement ───────────────────────────
    _print(f"\n❽  Burst simulation ({BURST_SIZE} frames)")

    burst_batches: Dict[str, List[tuple]] = {t: [] for t in all_op_types}
    for i in range(BURST_SIZE):
        frame_i = FRAME_BASE + 100 + i
        st_i = SESSION_TIME_BASE + float(i) * 0.1  # 100ms per frame ~10Hz

        raw_pkts = [
            build_car_telemetry_packet(uid, st_i, frame_i),
            build_lap_data_packet(uid, st_i, frame_i, lap_num=5),
            build_car_status_packet(uid, st_i, frame_i),
            build_motion_packet(uid, st_i, frame_i),
            build_car_damage_packet(uid, st_i, frame_i),
        ]
        for raw in raw_pkts:
            parsed = parse_f1_packet(raw)
            if parsed:
                for op_type, row in parsed_to_pg_ops(parsed):
                    if op_type in burst_batches:
                        burst_batches[op_type].append(row)

    burst_row_count = sum(len(v) for v in burst_batches.values())
    _ok(f"Generated {burst_row_count} ops from {BURST_SIZE} frames × 5 packets")

    t0 = time.perf_counter()
    with pool.connection() as conn:
        ok_burst = sink._flush(conn, burst_batches)
    burst_flush_ms = (time.perf_counter() - t0) * 1000
    flush_times.append(burst_flush_ms)
    rows_per_ms = burst_row_count / burst_flush_ms if burst_flush_ms > 0 else 0

    check(ok_burst, (
        f"Burst flush OK — {burst_row_count} ops in {burst_flush_ms:.1f} ms "
        f"({rows_per_ms:.0f} ops/ms)"
    ))

    # ── 9. WebSocket payload check ──────────────────────────────────────────
    _print("\n❾  WebSocket payload (TelemetryState)")
    from telemetry.state import TelemetryState
    state = TelemetryState()
    for pkt_dict in parsed_packets.values():
        state.update(pkt_dict)

    payload = state.get_latest()
    check(payload.get("speed") == 285,    f"payload.speed = {payload.get('speed')}")
    check(payload.get("gear")  == 7,      f"payload.gear  = {payload.get('gear')}")
    check(payload.get("session_uid") == VALIDATION_SESSION_UID,
          f"payload.session_uid = {payload.get('session_uid')}")
    di_payload = payload.get("driver_inputs", {})
    check(di_payload.get("speed") == 285,
          f"payload.driver_inputs.speed = {di_payload.get('speed')}")
    rs_payload = payload.get("race_state", {})
    check(rs_payload.get("lap_number") == 5,
          f"payload.race_state.lap_number = {rs_payload.get('lap_number')}")

    # Validate that the payload is JSON-serialisable (as the WebSocket endpoint does)
    try:
        payload_json = json.dumps(payload)
        check(len(payload_json) > 100, f"Payload JSON-serialisable ({len(payload_json)} chars)")
    except Exception as exc:
        check(False, "JSON serialisation", str(exc))

    # ── 10. Analytics endpoints ─────────────────────────────────────────────
    _print("\n❿  Analytics endpoints")
    from telemetry.analytics_db import (
        list_sessions, get_session_header_meta, get_driver_inputs,
        get_tyre_data, get_strategy_data, get_race_state,
        get_car_motion, compute_summary, compute_session_ml_readiness,
        compute_corpus_ml_readiness,
    )

    try:
        sessions = list_sessions(10)
        found = any(s["session_uid"] == str(VALIDATION_SESSION_UID) for s in sessions)
        check(found, f"list_sessions: validation session found ({len(sessions)} total)")
        labelled = next((s for s in sessions if s["session_uid"] == str(VALIDATION_SESSION_UID)), None)
        if labelled:
            check(bool(labelled.get("track_name")), f"list_sessions.track_name = {labelled.get('track_name')}")
            check("first_seen_at" in labelled, "list_sessions includes first_seen_at")
    except Exception as exc:
        check(False, "list_sessions", str(exc))

    try:
        meta = get_session_header_meta(VALIDATION_SESSION_UID)
        check(meta["track_id"] == 10,        f"meta.track_id = {meta['track_id']}")
        check(meta["track_length_m"] == 5303, f"meta.track_length_m = {meta['track_length_m']}")
        check(meta["weather"] == 0,           f"meta.weather = {meta['weather']}")
    except Exception as exc:
        check(False, "get_session_header_meta", str(exc))

    try:
        di_result = get_driver_inputs(VALIDATION_SESSION_UID, 0, 8000)
        check(len(di_result["points"]) > 0,  f"driver_inputs: {len(di_result['points'])} points")
        check(di_result["vehicle_idx"] == 0, f"driver_inputs.vehicle_idx = {di_result['vehicle_idx']}")
    except Exception as exc:
        check(False, "get_driver_inputs", str(exc))

    try:
        ty = get_tyre_data(VALIDATION_SESSION_UID, 0, 8000)
        check(len(ty["points"]) > 0, f"tyre_data: {len(ty['points'])} points")
    except Exception as exc:
        check(False, "get_tyre_data", str(exc))

    try:
        st_result = get_strategy_data(VALIDATION_SESSION_UID, 0, 8000)
        check(len(st_result["points"]) > 0, f"strategy_data: {len(st_result['points'])} points")
    except Exception as exc:
        check(False, "get_strategy_data", str(exc))

    try:
        rs_result = get_race_state(VALIDATION_SESSION_UID, 0, 8000)
        check(len(rs_result["points"]) > 0, f"race_state: {len(rs_result['points'])} points")
    except Exception as exc:
        check(False, "get_race_state", str(exc))

    try:
        mo = get_car_motion(VALIDATION_SESSION_UID, 0, 12000)
        check(len(mo["points"]) > 0, f"car_motion: {len(mo['points'])} points")
    except Exception as exc:
        check(False, "get_car_motion", str(exc))

    try:
        t0_summary = time.perf_counter()
        summary = compute_summary(VALIDATION_SESSION_UID, 0)
        summary_ms = (time.perf_counter() - t0_summary) * 1000
        check(summary["best_lap_ms"] is not None,
              f"compute_summary.best_lap_ms = {summary['best_lap_ms']} ({summary_ms:.1f} ms)")
        check(summary["pit_stops"] >= 0,
              f"compute_summary.pit_stops = {summary['pit_stops']}")
    except Exception as exc:
        check(False, "compute_summary", str(exc))

    try:
        ready = compute_session_ml_readiness(VALIDATION_SESSION_UID, 0)
        check(ready["overall"] in ("pass", "warn", "fail"),
              f"ml-readiness.overall = {ready['overall']}")
        check(len(ready.get("checks") or []) >= 8,
              f"ml-readiness.checks = {len(ready.get('checks') or [])}")
        corpus = compute_corpus_ml_readiness(10)
        check("track_count" in corpus, f"corpus.track_count = {corpus.get('track_count')}")
    except Exception as exc:
        check(False, "ml-readiness", str(exc))

    # ── 11. Continuous ingestion — SQL error probe ──────────────────────────
    _print("\n⓫  SQL error probe (continuous ingestion)")
    errors = 0
    for repeat in range(5):
        probe_frame = FRAME_BASE + 5000 + repeat * 50
        probe_batches: Dict[str, List[tuple]] = {t: [] for t in all_op_types}
        for i in range(50):
            for raw in [
                build_car_telemetry_packet(uid, SESSION_TIME_BASE + probe_frame + i * 0.1, probe_frame + i),
                build_lap_data_packet(uid, SESSION_TIME_BASE + probe_frame + i * 0.1, probe_frame + i),
            ]:
                parsed = parse_f1_packet(raw)
                if parsed:
                    for op_type, row in parsed_to_pg_ops(parsed):
                        if op_type in probe_batches:
                            probe_batches[op_type].append(row)

        t0_probe = time.perf_counter()
        with pool.connection() as conn:
            ok_probe = sink._flush(conn, probe_batches)
        probe_ms = (time.perf_counter() - t0_probe) * 1000
        flush_times.append(probe_ms)
        if not ok_probe:
            errors += 1

    check(errors == 0, f"0 SQL errors across 5 × 50-frame batches")

    # ── 12. Performance summary ──────────────────────────────────────────────
    _print("\n⓬  Performance summary")
    if flush_times:
        avg_ms = sum(flush_times) / len(flush_times)
        max_ms = max(flush_times)
        min_ms = min(flush_times)
        _print(f"     Flush count  : {len(flush_times)}")
        _print(f"     Min latency  : {min_ms:.1f} ms")
        _print(f"     Avg latency  : {avg_ms:.1f} ms")
        _print(f"     Max latency  : {max_ms:.1f} ms")
        _print(f"     Burst         : {burst_row_count} ops in {burst_flush_ms:.1f} ms  ({rows_per_ms:.0f} ops/ms)")
        if avg_ms > 200:
            warn(f"Average flush latency {avg_ms:.0f} ms exceeds 200 ms target")
        else:
            _ok(f"Latency within acceptable range (avg {avg_ms:.1f} ms)")

    # ── 13. Clean up ────────────────────────────────────────────────────────
    _print("\n⓭  Cleanup")
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM session WHERE session_uid = %s",
                        (VALIDATION_SESSION_UID,))
            deleted = cur.rowcount
        conn.commit()
    _ok(f"Removed validation session (cascade deleted {deleted} session row(s))")

    # Clean up drivers/teams created by participants packet
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM driver WHERE driver_id BETWEEN 1 AND %s",
                        (MAX_CARS_2026,))
            d_deleted = cur.rowcount
            cur.execute("DELETE FROM team WHERE team_id BETWEEN 1 AND 10")
            t_deleted = cur.rowcount
            cur.execute("DELETE FROM track WHERE track_id = 10")
        conn.commit()
    _ok(f"Removed {d_deleted} drivers, {t_deleted} teams, 1 track")

    # ── Summary ──────────────────────────────────────────────────────────────
    _print("\n══════════════════════════════════════════════")
    _print(f"  PASSED: {PASS}   FAILED: {FAIL}   WARNINGS: {len(WARNINGS)}")
    if WARNINGS:
        for w in WARNINGS:
            _print(f"  ⚠  {w}")
    _print("══════════════════════════════════════════════\n")

    if FAIL > 0:
        sys.exit(1)


if __name__ == "__main__":
    run_validation()
