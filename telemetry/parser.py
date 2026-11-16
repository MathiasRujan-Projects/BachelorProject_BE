from __future__ import annotations

import json
import logging
import struct
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)
_position_zero_logged: set[int] = set()  # session_uids already warned about position=0
_session_uid_remap_logged: set[int] = set()

# --- Packet IDs (F1 25/26 EA spec) ---
PACKET_ID_MOTION = 0
PACKET_ID_SESSION = 1
PACKET_ID_LAP_DATA = 2
PACKET_ID_EVENT = 3
PACKET_ID_PARTICIPANTS = 4
PACKET_ID_CAR_SETUPS = 5
PACKET_ID_CAR_TELEMETRY = 6
PACKET_ID_CAR_STATUS = 7
PACKET_ID_FINAL_CLASSIFICATION = 8
PACKET_ID_CAR_DAMAGE = 10
PACKET_ID_SESSION_HISTORY = 11
PACKET_ID_TYRE_SETS = 12
PACKET_ID_MOTION_EX = 13
PACKET_ID_LAP_POSITIONS = 15
PACKET_ID_CAR_TELEMETRY_2 = 16

CAR_TELEMETRY_2_CAR_SIZE = 10
# F1 26 PacketLapPositionsData: header, numLaps, lapStart, positionForVehicleIdx[50][24].
LAP_POSITIONS_MAX_LAPS = 50
LAP_POSITIONS_PACKET_SIZE = 1231
# Packed CarSetupData (F1 25/26 spec): 50 bytes + float m_nextFrontWingValue after the array.
CAR_SETUP_SIZE = 50
MARSHAL_ZONES_MAX = 21
MARSHAL_ZONE_SIZE = 5

# F1 26 PacketTyreSetsData: header, carIdx, 20 x TyreSetData (13 dry + 7 wet), fittedIdx.
TYRE_SETS_COUNT = 20
TYRE_SET_SIZE = 10
TYRE_SETS_PACKET_SIZE = 231

# F1 26 PacketSessionHistoryData: header, carIdx, numLaps, numTyreStints, 4 best-lap/sector lap
# numbers, 100 x LapHistoryData (14 bytes), 8 x TyreStintHistoryData (3 bytes). One car per packet.
SESSION_HISTORY_PACKET_SIZE = 1460
SESSION_HISTORY_LAPS = 100
LAP_HISTORY_SIZE = 14
SESSION_HISTORY_STINTS = 8
STINT_HISTORY_SIZE = 3
STINT_END_CURRENT = 255

# F1 26 PacketFinalClassificationData: header, numCars, 24 x FinalClassificationData (46 bytes).
FINAL_CLASSIFICATION_PACKET_SIZE = 1134
FINAL_CLASSIFICATION_CAR_SIZE = 46
FINAL_CLASSIFICATION_STINTS = 8

# F1 26 PacketSessionData (926 bytes), offsets after the header. The weather forecast
# array (64 x 8 bytes) sits between the marshal zones and the pit-window fields.
SESSION_2026_SIZE = 926
SESSION_2026_PIT_SPEED_LIMIT = 13
SESSION_2026_NUM_FORECAST = 126
SESSION_2026_FORECAST_SAMPLES = 127
WEATHER_FORECAST_SAMPLE_SIZE = 8
WEATHER_FORECAST_MAX = 64
SESSION_2026_FORECAST_ACCURACY = 639
SESSION_2026_PIT_WINDOW_IDEAL = 653
SESSION_2026_PIT_WINDOW_LATEST = 654
SESSION_2026_PIT_REJOIN_POSITION = 655
SESSION_2026_NUM_SC_PERIODS = 676
SESSION_2026_NUM_VSC_PERIODS = 677
SESSION_2026_NUM_RED_FLAG_PERIODS = 678
SESSION_2026_SECTOR2_START = 716

# F1 26 actual compounds (16..22 dry, 22 = C6) and inter / wet.
F1_26_TYRE_COMPOUNDS = frozenset({7, 8, 16, 17, 18, 19, 20, 21, 22})

PACKET_HEADER_SIZE = 29
PARTICIPANT_NAME_LEN = 32
PACKET_FORMAT_2025 = 2025
PACKET_FORMAT_2026 = 2026

HEADER_FORMAT = "<HBBBBBQfIIBB"

# F1 m_sessionUID is uint64; PostgreSQL BIGINT is signed int64 (±2^63-1).
_U64_MASK = (1 << 64) - 1
_PG_BIGINT_MAX = (1 << 63) - 1


def session_uid_to_pg(uid: int) -> int:
    """
    Reinterpret F1 uint64 sessionUID as signed int64 for PostgreSQL BIGINT.

    Wire values with the high bit set are > 2^63-1 and would raise
    NumericValueOutOfRange on INSERT; two's-complement reinterpretation keeps
    the same 64-bit identity and stays inside BIGINT.
    """
    u = int(uid) & _U64_MASK
    if u > _PG_BIGINT_MAX:
        if u not in _session_uid_remap_logged:
            _session_uid_remap_logged.add(u)
            logger.info(
                "session_uid %s exceeds signed BIGINT; storing as %s",
                u,
                u - (1 << 64),
            )
        return u - (1 << 64)
    return u


def session_uid_to_api_str(uid: int) -> str:
    """Serialize a (possibly signed) session_uid as unsigned decimal for APIs/UI."""
    i = int(uid)
    if i < 0:
        return str(i + (1 << 64))
    return str(i & _U64_MASK)


@dataclass(frozen=True)
class UdpLayout:
    """Per-format struct sizes and field offsets (F1 25 vs F1 26 UDP)."""

    packet_format: int
    max_cars: int
    car_motion_size: int
    motion_struct: str
    motion_g_quantized: bool
    car_telemetry_size: int
    tyre_pressure_offset: int
    lap_data_size: int
    car_status_size: int
    status_compound_offset: int
    status_vehicle_fia_flags_offset: int
    status_engine_power_ice_offset: int
    status_engine_power_mguk_offset: int
    status_ers_store_offset: int
    status_ers_deploy_offset: int
    status_ers_mguk_offset: int
    status_ers_mguh_offset: int
    status_ers_harvest_limit_offset: int
    status_ers_deployed_offset: int
    participant_size: int
    participant_wide_ids: bool
    car_damage_size: int
    car_setup_size: int


LAYOUT_2025 = UdpLayout(
    packet_format=PACKET_FORMAT_2025,
    max_cars=22,
    car_motion_size=60,
    motion_struct="<6f6h3f3f",
    motion_g_quantized=False,
    car_telemetry_size=60,
    tyre_pressure_offset=40,
    lap_data_size=57,
    car_status_size=55,
    status_compound_offset=25,
    status_vehicle_fia_flags_offset=28,
    status_engine_power_ice_offset=29,
    status_engine_power_mguk_offset=33,
    status_ers_store_offset=37,
    status_ers_deploy_offset=41,
    status_ers_mguk_offset=42,
    status_ers_mguh_offset=46,
    status_ers_harvest_limit_offset=-1,
    status_ers_deployed_offset=50,
    participant_size=57,
    participant_wide_ids=False,
    car_damage_size=46,
    car_setup_size=50,
)

LAYOUT_2026 = UdpLayout(
    packet_format=PACKET_FORMAT_2026,
    max_cars=24,
    car_motion_size=54,
    motion_struct="<6f6h3h3f",
    motion_g_quantized=True,
    car_telemetry_size=59,
    tyre_pressure_offset=39,
    lap_data_size=57,
    car_status_size=59,
    # Same prefix as 2025. The extra 4 bytes are m_ersHarvestLimitPerLap, after the two harvest floats.
    status_compound_offset=25,
    status_vehicle_fia_flags_offset=28,
    status_engine_power_ice_offset=29,
    status_engine_power_mguk_offset=33,
    status_ers_store_offset=37,
    status_ers_deploy_offset=41,
    status_ers_mguk_offset=42,
    status_ers_mguh_offset=46,
    status_ers_harvest_limit_offset=50,
    status_ers_deployed_offset=54,
    participant_size=60,
    participant_wide_ids=True,
    car_damage_size=46,
    car_setup_size=50,
)


def _layout_for_packet(packet: bytes) -> UdpLayout:
    if len(packet) >= 2:
        packet_format = int(struct.unpack_from("<H", packet, 0)[0])
        if packet_format >= PACKET_FORMAT_2026:
            return LAYOUT_2026
    return LAYOUT_2025

MAX_ERS_STORE_ENERGY_J = 4_000_000.0

# Tyre / wheel array order in UDP packets (RL, RR, FL, FR) — see Motion Ex comment in spec.
TYRE_RL, TYRE_RR, TYRE_FL, TYRE_FR = 0, 1, 2, 3

TRACK_ID_TO_NAME = {
    0: "Melbourne",
    1: "Paul Ricard",
    2: "Shanghai",
    3: "Sakhir (Bahrain)",
    4: "Catalunya",
    5: "Monaco",
    6: "Montreal",
    7: "Silverstone",
    8: "Hockenheim",
    9: "Hungaroring",
    10: "Spa",
    11: "Monza",
    12: "Singapore",
    13: "Suzuka",
    14: "Abu Dhabi",
    15: "Texas",
    16: "Brazil",
    17: "Austria",
    18: "Sochi",
    19: "Mexico",
    20: "Baku (Azerbaijan)",
    21: "Sakhir Short",
    22: "Silverstone Short",
    23: "Texas Short",
    24: "Suzuka Short",
    25: "Hanoi",
    26: "Zandvoort",
    27: "Imola",
    28: "Portimao",
    29: "Jeddah",
    30: "Miami",
    31: "Las Vegas",
    32: "Losail",
    39: "Silverstone (Reverse)",
    40: "Austria (Reverse)",
    41: "Zandvoort (Reverse)",
    42: "Madrid",
}


def _clamp(value: float, minimum: float = 0.0, maximum: float = 1.0) -> float:
    return max(minimum, min(maximum, value))


def _unpack_header(packet: bytes) -> Optional[Tuple[Any, ...]]:
    if len(packet) < PACKET_HEADER_SIZE:
        return None
    try:
        return struct.unpack_from(HEADER_FORMAT, packet, 0)
    except struct.error:
        return None


def _header_meta(header: Tuple[Any, ...]) -> Dict[str, Any]:
    return {
        "packet_format": int(header[0]),
        "session_uid": int(header[6]),
        "session_time": float(header[7]),
        "frame_identifier": int(header[8]),
        "overall_frame_identifier": int(header[9]),
        "player_car_index": int(header[10]),
        "secondary_player_car_index": int(header[11]),
    }


def _four_tyres_to_corners(four: List[Any]) -> Dict[str, Any]:
    """Map RL,RR,FL,FR array to explicit corner keys."""
    rl, rr, fl, fr = four[0], four[1], four[2], four[3]
    return {
        "tyre_rl": rl,
        "tyre_rr": rr,
        "tyre_fl": fl,
        "tyre_fr": fr,
    }


def _delta_total_ms(ms_part: int, minutes_part: int) -> int:
    return int(minutes_part) * 60_000 + int(ms_part)


def _motion_g_values(g_lat: Any, g_long: Any, g_vert: Any, layout: UdpLayout) -> Tuple[float, float, float]:
    if layout.motion_g_quantized:
        scale = 1000.0
        return float(g_lat) / scale, float(g_long) / scale, float(g_vert) / scale
    return float(g_lat), float(g_long), float(g_vert)


def _parse_motion(packet: bytes, player_car_index: int, layout: UdpLayout) -> Optional[Dict[str, Any]]:
    need = PACKET_HEADER_SIZE + layout.max_cars * layout.car_motion_size
    if len(packet) < need:
        return None

    cars: List[Dict[str, float | int]] = []
    for car_idx in range(layout.max_cars):
        base = PACKET_HEADER_SIZE + car_idx * layout.car_motion_size
        (
            wx,
            wy,
            wz,
            vx,
            vy,
            vz,
            _fwd_x,
            _fwd_y,
            _fwd_z,
            _rgt_x,
            _rgt_y,
            _rgt_z,
            g_lat,
            g_long,
            g_vert,
            yaw,
            pitch,
            roll,
        ) = struct.unpack_from(layout.motion_struct, packet, base)
        cars.append({"index": car_idx, "x": round(float(wx), 3), "z": round(float(wz), 3)})

    base = PACKET_HEADER_SIZE + player_car_index * layout.car_motion_size
    (
        pos_x,
        pos_y,
        pos_z,
        vel_x,
        vel_y,
        vel_z,
        _fwd_x,
        _fwd_y,
        _fwd_z,
        _rgt_x,
        _rgt_y,
        _rgt_z,
        g_lat,
        g_long,
        g_vert,
        yaw,
        pitch,
        roll,
    ) = struct.unpack_from(layout.motion_struct, packet, base)
    g_lat_f, g_long_f, g_vert_f = _motion_g_values(g_lat, g_long, g_vert, layout)

    car_motion = {
        "pos_x": round(float(pos_x), 4),
        "pos_y": round(float(pos_y), 4),
        "pos_z": round(float(pos_z), 4),
        "vel_x": round(float(vel_x), 4),
        "vel_y": round(float(vel_y), 4),
        "vel_z": round(float(vel_z), 4),
        "g_force_lat": round(g_lat_f, 4),
        "g_force_long": round(g_long_f, 4),
        "g_force_vert": round(g_vert_f, 4),
        "yaw": round(float(yaw), 6),
        "pitch": round(float(pitch), 6),
        "roll": round(float(roll), 6),
    }

    return {
        "position": {"x": round(float(pos_x), 3), "z": round(float(pos_z), 3)},
        "cars": cars,
        "car_motion": car_motion,
    }


# PacketMotionExData (id 13): player-only extras after the header. Arrays are RL, RR, FL, FR.
# Offsets: susp pos/vel/acc (0/16/32), wheel speed (48), slip ratio (64), slip angle (80).
_MOTION_EX_WHEEL_SPEED = 48
_MOTION_EX_SLIP_RATIO = 64
_MOTION_EX_SLIP_ANGLE = 80
_MOTION_EX_MIN = PACKET_HEADER_SIZE + 96
# Published F1 26 PacketMotionExData (header + the struct in the 2026 UDP spec). Not enforced.
PUBLISHED_F1_26_MOTION_EX_BYTES = 273


def motion_ex_assumed_layout() -> Dict[str, int]:
    """Offsets the live parser reads. A capture must confirm these; see live_diagnostics."""
    return {
        "header_bytes": PACKET_HEADER_SIZE,
        "wheel_speed": _MOTION_EX_WHEEL_SPEED,
        "slip_ratio": _MOTION_EX_SLIP_RATIO,
        "slip_angle": _MOTION_EX_SLIP_ANGLE,
        "min_packet_bytes": _MOTION_EX_MIN,
        "published_f1_26_bytes": PUBLISHED_F1_26_MOTION_EX_BYTES,
    }


def _parse_motion_ex(packet: bytes) -> Optional[Dict[str, Any]]:
    """Wheel slip / speed for the player car. Missing or short packets → None (no invented values)."""
    if len(packet) < _MOTION_EX_MIN:
        return None
    base = PACKET_HEADER_SIZE

    def four(offset: int) -> List[float]:
        return [round(float(x), 5) for x in struct.unpack_from("<4f", packet, base + offset)]

    return {
        "wheel": {
            "speed": four(_MOTION_EX_WHEEL_SPEED),
            "slip_ratio": four(_MOTION_EX_SLIP_RATIO),
            "slip_angle": four(_MOTION_EX_SLIP_ANGLE),
        }
    }


def _zone_sector(
    start_fraction: float,
    sector2_start_m: Optional[float],
    sector3_start_m: Optional[float],
    track_length: int,
) -> Optional[int]:
    """1-based racing sector that contains a marshal-zone start, or None without boundaries."""
    if sector2_start_m is None or sector3_start_m is None or track_length <= 0:
        return None
    dist = start_fraction * track_length
    if dist < sector2_start_m:
        return 1
    if dist < sector3_start_m:
        return 2
    return 3


def _sector_flags(
    zones: List[Tuple[float, int]],
    sector2_start_m: Optional[float],
    sector3_start_m: Optional[float],
    track_length: int,
) -> Tuple[int, int, int]:
    """Worst flag per racing sector. A zone spans [start_i, start_{i+1}) and counts in every sector it overlaps."""
    flags = [0, 0, 0]
    if not zones or sector2_start_m is None or sector3_start_m is None or track_length <= 0:
        return flags[0], flags[1], flags[2]
    bounds = [
        (0.0, sector2_start_m / track_length),
        (sector2_start_m / track_length, sector3_start_m / track_length),
        (sector3_start_m / track_length, 1.0),
    ]
    ordered = sorted(zones, key=lambda z: z[0])
    for i, (start, flag) in enumerate(ordered):
        if flag <= 0:
            continue
        end = ordered[i + 1][0] if i + 1 < len(ordered) else 1.0
        for s, (lo, hi) in enumerate(bounds):
            if start < hi and end > lo:
                flags[s] = max(flags[s], flag)
    return flags[0], flags[1], flags[2]


def _session_pit_fields(packet: bytes, total_laps: int) -> Dict[str, Optional[int]]:
    """F1 26 pit speed limit and the game's own pit window / rejoin prediction (player car).

    0 means "not set" in the game; laps past the race distance and positions
    past the grid are treated as not set too.
    """
    h = PACKET_HEADER_SIZE
    limit = int(packet[h + SESSION_2026_PIT_SPEED_LIMIT])
    ideal = int(packet[h + SESSION_2026_PIT_WINDOW_IDEAL])
    latest = int(packet[h + SESSION_2026_PIT_WINDOW_LATEST])
    rejoin = int(packet[h + SESSION_2026_PIT_REJOIN_POSITION])

    def lap_or_none(v: int) -> Optional[int]:
        return v if 0 < v and (total_laps <= 0 or v <= total_laps) else None

    return {
        "pit_speed_limit_kph": limit if 0 < limit <= 120 else None,
        "pit_window_ideal_lap": lap_or_none(ideal),
        "pit_window_latest_lap": lap_or_none(latest),
        "pit_rejoin_position": rejoin if 0 < rejoin <= LAYOUT_2026.max_cars else None,
    }


def _session_live_extras(packet: bytes) -> Dict[str, Any]:
    """Weather forecast and SC/VSC/red-flag period counts. Live session dict only; not persisted."""
    h = PACKET_HEADER_SIZE
    if len(packet) < SESSION_2026_SIZE:
        return {}
    n = min(int(packet[h + SESSION_2026_NUM_FORECAST]), WEATHER_FORECAST_MAX)
    samples: List[Dict[str, int]] = []
    base = h + SESSION_2026_FORECAST_SAMPLES
    for i in range(n):
        off = base + i * WEATHER_FORECAST_SAMPLE_SIZE
        if off + WEATHER_FORECAST_SAMPLE_SIZE > len(packet):
            break
        session_type, time_offset, weather, track_t, track_chg, air_t, air_chg, rain = struct.unpack_from(
            "<BBBbbbbB", packet, off
        )
        samples.append(
            {
                "session_type": int(session_type),
                "time_offset_min": int(time_offset),
                "weather": int(weather),
                "track_temperature": int(track_t),
                "track_temperature_change": int(track_chg),
                "air_temperature": int(air_t),
                "air_temperature_change": int(air_chg),
                "rain_percentage": int(rain),
            }
        )
    accuracy = int(packet[h + SESSION_2026_FORECAST_ACCURACY])
    return {
        "weather_forecast": samples,
        "forecast_accuracy": accuracy if accuracy in (0, 1) else None,
        "num_safety_car_periods": int(packet[h + SESSION_2026_NUM_SC_PERIODS]),
        "num_virtual_safety_car_periods": int(packet[h + SESSION_2026_NUM_VSC_PERIODS]),
        "num_red_flag_periods": int(packet[h + SESSION_2026_NUM_RED_FLAG_PERIODS]),
    }


def empty_lap_positions(session_uid: int = 0) -> Dict[str, Any]:
    return {"session_uid": int(session_uid or 0), "by_lap": {}, "segments": []}


def merge_lap_positions(
    store: Optional[Dict[str, Any]], segment: Dict[str, Any], session_uid: int
) -> Dict[str, Any]:
    """Combine Packet 15 segments. 0 means no record for that cell; a new segment replaces its range."""
    uid = int(session_uid or 0)
    if not store or int(store.get("session_uid") or 0) != uid:
        out: Dict[str, Any] = empty_lap_positions(uid)
    else:
        out = {
            "session_uid": uid,
            "by_lap": {int(k): dict(v) for k, v in (store.get("by_lap") or {}).items()},
            "segments": list(store.get("segments") or []),
        }
    try:
        lap_start = int(segment.get("lap_start") or 0)
        num_laps = int(segment.get("num_laps") or 0)
    except (TypeError, ValueError):
        return out
    grid = segment.get("positions")
    if not isinstance(grid, list) or num_laps <= 0:
        return out
    by_lap: Dict[int, Dict[int, int]] = out["by_lap"]
    for i in range(min(num_laps, len(grid))):
        lap_number = lap_start + i + 1
        row = grid[i]
        if not isinstance(row, list):
            continue
        cars: Dict[int, int] = {}
        for car_idx, pos in enumerate(row):
            try:
                p = int(pos)
            except (TypeError, ValueError):
                continue
            if p > 0:
                cars[car_idx] = p
        if cars:
            by_lap[lap_number] = cars
        else:
            by_lap.pop(lap_number, None)
    sig = {"lap_start": lap_start, "num_laps": num_laps}
    segs = [s for s in out["segments"] if isinstance(s, dict) and s.get("lap_start") != lap_start]
    segs.append(sig)
    out["segments"] = sorted(segs, key=lambda s: int(s.get("lap_start") or 0))
    out["by_lap"] = by_lap
    return out


def _parse_session(packet: bytes) -> Optional[Dict[str, Any]]:
    h = PACKET_HEADER_SIZE
    if len(packet) < h + 124:
        return None

    weather = int(packet[h + 0])
    track_temperature = int(struct.unpack_from("<b", packet, h + 1)[0])
    air_temperature = int(struct.unpack_from("<b", packet, h + 2)[0])
    total_laps = int(packet[h + 3])
    track_length = int(struct.unpack_from("<H", packet, h + 4)[0])
    session_type = int(packet[h + 6])
    track_id = int(struct.unpack_from("<b", packet, h + 7)[0])
    session_time_left = int(struct.unpack_from("<H", packet, h + 9)[0])
    session_duration = int(struct.unpack_from("<H", packet, h + 11)[0])

    # Fixed 21 marshal zones × 5 bytes + safety car index (see PacketSessionData)
    safety_car_offset = h + 19 + (MARSHAL_ZONES_MAX * MARSHAL_ZONE_SIZE)
    if len(packet) <= safety_car_offset:
        return None
    safety_car_status = int(packet[safety_car_offset])

    num_zones = min(int(packet[h + 18]), MARSHAL_ZONES_MAX)
    zones: List[Tuple[float, int]] = []
    for i in range(num_zones):
        zone_start, zone_flag = struct.unpack_from("<fb", packet, h + 19 + i * MARSHAL_ZONE_SIZE)
        zones.append((float(zone_start), int(zone_flag)))

    f1_26 = _layout_for_packet(packet).packet_format >= PACKET_FORMAT_2026 and len(packet) >= SESSION_2026_SIZE
    # F1 25 closes PacketSessionData with the sector starts; F1 26 has aero/DRS zones after them.
    sector2_start_m: Optional[float] = None
    sector3_start_m: Optional[float] = None
    sector_offset = h + SESSION_2026_SECTOR2_START if f1_26 else len(packet) - 8
    if len(packet) >= safety_car_offset + 8 and sector_offset + 8 <= len(packet):
        s2, s3 = struct.unpack_from("<ff", packet, sector_offset)
        if 0.0 < s2 < s3 and (track_length <= 0 or s3 < track_length):
            sector2_start_m = round(float(s2), 2)
            sector3_start_m = round(float(s3), 2)

    pit = _session_pit_fields(packet, total_laps) if f1_26 else {}
    extras = _session_live_extras(packet) if f1_26 else {}

    sector_flags = _sector_flags(zones, sector2_start_m, sector3_start_m, track_length)
    marshal_zones = [
        {"start": round(start, 4), "flag": flag, "sector": _zone_sector(start, sector2_start_m, sector3_start_m, track_length)}
        for start, flag in zones
    ]

    header = _unpack_header(packet)
    session_uid = int(header[6]) if header else 0

    track_name = TRACK_ID_TO_NAME.get(track_id, "Unknown")
    session_data = {
        "session_uid": session_uid,
        "track_id": track_id,
        "track_length": track_length,
        "total_laps": total_laps,
        "weather": weather,
        "track_temperature": track_temperature,
        "air_temperature": air_temperature,
        "session_type": session_type,
        "session_time_left": session_time_left,
        "session_duration": session_duration,
        "safety_car_status": safety_car_status,
        "sector1_flag": sector_flags[0],
        "sector2_flag": sector_flags[1],
        "sector3_flag": sector_flags[2],
        "marshal_zones": marshal_zones,
        "sector2_start_m": sector2_start_m,
        "sector3_start_m": sector3_start_m,
        **pit,
    }

    return {
        "session": {
            "track_length_m": track_length,
            "track_id": track_id,
            "track_name": track_name,
            "total_laps": total_laps,
            "session_type": session_type,
            "safety_car_status": safety_car_status,
            **pit,
            **extras,
        },
        "session_data": session_data,
    }


def _parse_car_telemetry(packet: bytes, player_car_index: int, layout: UdpLayout) -> Optional[Dict[str, Any]]:
    trailer = PACKET_HEADER_SIZE + layout.max_cars * layout.car_telemetry_size
    if len(packet) < trailer + 3:
        return None

    suggested_gear = int(struct.unpack_from("<b", packet, trailer + 2)[0])

    def one_car(car_idx: int) -> Optional[Dict[str, Any]]:
        car_offset = PACKET_HEADER_SIZE + car_idx * layout.car_telemetry_size
        if len(packet) < car_offset + layout.car_telemetry_size:
            return None
        speed, throttle, steer, brake = struct.unpack_from("<Hfff", packet, car_offset)
        clutch = int(packet[car_offset + 14])
        gear = int(struct.unpack_from("<b", packet, car_offset + 15)[0])
        engine_rpm = int(struct.unpack_from("<H", packet, car_offset + 16)[0])
        drs = int(packet[car_offset + 18])
        brakes_temp = list(struct.unpack_from("<4H", packet, car_offset + 22))
        tyres_surface = list(struct.unpack_from("<4B", packet, car_offset + 30))
        tyres_inner = list(struct.unpack_from("<4B", packet, car_offset + 34))
        press_off = layout.tyre_pressure_offset
        tyres_pressure = [round(float(x), 3) for x in struct.unpack_from("<4f", packet, car_offset + press_off)]
        engine_temp = int(packet[car_offset + 38]) if layout.packet_format >= PACKET_FORMAT_2026 else int(
            struct.unpack_from("<H", packet, car_offset + 38)[0]
        )

        corners_surf = _four_tyres_to_corners(tyres_surface)
        corners_inner = _four_tyres_to_corners(tyres_inner)
        corners_press = _four_tyres_to_corners(tyres_pressure)
        corners_brake = _four_tyres_to_corners(brakes_temp)

        driver_inputs = {
            "speed": int(speed),
            "throttle": round(_clamp(float(throttle)), 4),
            "brake": round(_clamp(float(brake)), 4),
            "steer": round(float(steer), 4),
            "clutch": clutch,
            "gear": gear,
            "engine_rpm": engine_rpm,
            "drs": drs,
            "suggested_gear": suggested_gear if car_idx == player_car_index else 0,
        }

        tyre_data = {
            "tyre_temp_surface_fl": corners_surf["tyre_fl"],
            "tyre_temp_surface_fr": corners_surf["tyre_fr"],
            "tyre_temp_surface_rl": corners_surf["tyre_rl"],
            "tyre_temp_surface_rr": corners_surf["tyre_rr"],
            "tyre_temp_inner_fl": corners_inner["tyre_fl"],
            "tyre_temp_inner_fr": corners_inner["tyre_fr"],
            "tyre_temp_inner_rl": corners_inner["tyre_rl"],
            "tyre_temp_inner_rr": corners_inner["tyre_rr"],
            "tyre_pressure_fl": corners_press["tyre_fl"],
            "tyre_pressure_fr": corners_press["tyre_fr"],
            "tyre_pressure_rl": corners_press["tyre_rl"],
            "tyre_pressure_rr": corners_press["tyre_rr"],
            "tyre_wear_fl": None,
            "tyre_wear_fr": None,
            "tyre_wear_rl": None,
            "tyre_wear_rr": None,
            "tyre_age_laps": None,
            "tyre_compound_actual": None,
            "tyre_compound_visual": None,
        }

        return {
            "driver_inputs": driver_inputs,
            "tyre_partial": tyre_data,
            "engine_temp": engine_temp,
            "brakes_temp": [
                corners_brake["tyre_rl"],
                corners_brake["tyre_rr"],
                corners_brake["tyre_fl"],
                corners_brake["tyre_fr"],
            ],
        }

    player = one_car(player_car_index)
    if player is None:
        return None

    di = player["driver_inputs"]
    tp = player["tyre_partial"]

    cars_telemetry: List[Dict[str, Any]] = []
    for car_idx in range(layout.max_cars):
        car_offset = PACKET_HEADER_SIZE + car_idx * layout.car_telemetry_size
        if len(packet) < car_offset + 19:
            continue
        speed, throttle, steer, brake = struct.unpack_from("<Hfff", packet, car_offset)
        cars_telemetry.append(
            {
                "index": car_idx,
                "speed": int(speed),
                "throttle": round(_clamp(float(throttle)), 4),
                "brake": round(_clamp(float(brake)), 4),
                "steer": round(float(steer), 4),
                "gear": int(struct.unpack_from("<b", packet, car_offset + 15)[0]),
                "drs": int(packet[car_offset + 18]),
            }
        )

    return {
        "speed": di["speed"],
        "throttle": di["throttle"],
        "brake": di["brake"],
        "gear": di["gear"],
        "engine_temp": player["engine_temp"],
        "tyres": {
            "surface_temp": [
                tp["tyre_temp_surface_rl"],
                tp["tyre_temp_surface_rr"],
                tp["tyre_temp_surface_fl"],
                tp["tyre_temp_surface_fr"],
            ],
            "inner_temp": [
                tp["tyre_temp_inner_rl"],
                tp["tyre_temp_inner_rr"],
                tp["tyre_temp_inner_fl"],
                tp["tyre_temp_inner_fr"],
            ],
            "pressure": [
                tp["tyre_pressure_rl"],
                tp["tyre_pressure_rr"],
                tp["tyre_pressure_fl"],
                tp["tyre_pressure_fr"],
            ],
            "brakes_temp": player["brakes_temp"],
        },
        "driver_inputs": di,
        "tyre_data": tp,
        "cars_telemetry": cars_telemetry,
    }


def _parse_lap_data(packet: bytes, player_car_index: int, layout: UdpLayout) -> Optional[Dict[str, Any]]:
    car_offset = PACKET_HEADER_SIZE + player_car_index * layout.lap_data_size
    if len(packet) < car_offset + layout.lap_data_size:
        return None

    last_lap_ms = int(struct.unpack_from("<I", packet, car_offset + 0)[0])
    current_lap_ms = int(struct.unpack_from("<I", packet, car_offset + 4)[0])

    sector_1_ms_part = int(struct.unpack_from("<H", packet, car_offset + 8)[0])
    sector_1_minutes = int(packet[car_offset + 10])
    sector_2_ms_part = int(struct.unpack_from("<H", packet, car_offset + 11)[0])
    sector_2_minutes = int(packet[car_offset + 13])

    player_delta_front_ms = int(struct.unpack_from("<H", packet, car_offset + 14)[0])
    player_delta_front_min = int(packet[car_offset + 16])
    player_delta_leader_ms = int(struct.unpack_from("<H", packet, car_offset + 17)[0])
    player_delta_leader_min = int(packet[car_offset + 19])

    lap_distance_m = float(struct.unpack_from("<f", packet, car_offset + 20)[0])
    total_distance_m = float(struct.unpack_from("<f", packet, car_offset + 24)[0])
    player_position = int(packet[car_offset + 32])
    current_lap_num = int(packet[car_offset + 33])

    
    pit_status = int(packet[car_offset + 34])
    num_pit_stops = int(packet[car_offset + 35])
    sector = int(packet[car_offset + 36])
    current_lap_invalid = int(packet[car_offset + 37])
    penalties = int(packet[car_offset + 38])
    total_warnings = int(packet[car_offset + 39])
    unserved_drive_through = int(packet[car_offset + 41])
    unserved_stop_go = int(packet[car_offset + 42])
    driver_status = int(packet[car_offset + 44])
    result_status = int(packet[car_offset + 45])
    pit_lane_timer_active = 1 if packet[car_offset + 46] else 0
    pit_lane_time_ms = int(struct.unpack_from("<H", packet, car_offset + 47)[0])
    pit_stop_timer_ms = int(struct.unpack_from("<H", packet, car_offset + 49)[0])
    pit_stop_should_serve_pen = 1 if packet[car_offset + 51] else 0
    speed_trap_fastest_speed = float(struct.unpack_from("<f", packet, car_offset + 52)[0])

    sector_1_total_ms = (sector_1_minutes * 60_000) + sector_1_ms_part
    sector_2_total_ms = (sector_2_minutes * 60_000) + sector_2_ms_part

    if sector not in (0, 1, 2):
        sector = 0
    if current_lap_ms < 0 or current_lap_ms > 600_000:
        current_lap_ms = 0
    if lap_distance_m < 50.0 and current_lap_ms > 120_000:
        current_lap_ms = 0
    if lap_distance_m < 50.0 and current_lap_ms < 20_000:
        sector = 0
    if sector_1_total_ms < 0 or sector_1_total_ms > 180_000:
        sector_1_total_ms = 0
    if sector_2_total_ms < 0 or sector_2_total_ms > 180_000:
        sector_2_total_ms = 0

    if current_lap_num <= 1 or (lap_distance_m < 50.0 and current_lap_ms < 5000):
        last_lap_ms = 0

    if sector <= 0:
        sector_1_display = max(0, current_lap_ms)
        sector_2_display = 0
        sector_3_display = 0
    elif sector == 1:
        sector_1_display = max(0, sector_1_total_ms)
        if sector_1_total_ms > 0:
            sector_2_display = max(0, current_lap_ms - sector_1_total_ms)
        else:
            sector_2_display = max(0, current_lap_ms)
        sector_3_display = 0
    else:
        sector_1_display = max(0, sector_1_total_ms)
        sector_2_display = max(0, sector_2_total_ms)
        if sector_1_total_ms == 0 or sector_2_total_ms == 0:
            sector_3_display = 0
        else:
            sector_3_display = max(0, current_lap_ms - sector_1_total_ms - sector_2_total_ms)

    cars_progress: List[Dict[str, Any]] = []
    for car_idx in range(layout.max_cars):
        base = PACKET_HEADER_SIZE + car_idx * layout.lap_data_size
        if len(packet) < base + layout.lap_data_size:
            continue
        car_last_lap_ms = int(struct.unpack_from("<I", packet, base + 0)[0])
        row_delta_front_ms = int(struct.unpack_from("<H", packet, base + 14)[0])
        row_delta_front_min = int(packet[base + 16])
        row_delta_leader_ms = int(struct.unpack_from("<H", packet, base + 17)[0])
        row_delta_leader_min = int(packet[base + 19])
        car_lap_distance = float(struct.unpack_from("<f", packet, base + 20)[0])
        car_total_distance = float(struct.unpack_from("<f", packet, base + 24)[0])
        car_sc_delta = float(struct.unpack_from("<f", packet, base + 28)[0])
        row_position = int(packet[base + 32])
        current_lap_num_car = int(packet[base + 33])
        pit_status_car = int(packet[base + 34])
        num_pit_stops_car = int(packet[base + 35])
        current_lap_invalid_car = int(packet[base + 37])
        penalties_car = int(packet[base + 38])
        grid_position_car = int(packet[base + 43])
        driver_status_car = int(packet[base + 44])
        car_result_status = int(packet[base + 45])
        delta_leader = _delta_total_ms(row_delta_leader_ms, row_delta_leader_min)
        delta_front = _delta_total_ms(row_delta_front_ms, row_delta_front_min)
        cars_progress.append(
            {
                "index": car_idx,
                "position": row_position,
                "delta_to_leader_ms": delta_leader,
                "delta_to_car_in_front_ms": delta_front,
                "current_lap_num": current_lap_num_car,
                "pit_status": pit_status_car,
                "lap_distance_m": round(car_lap_distance, 2),
                "total_distance_m": round(car_total_distance, 2),
                "result_status": car_result_status,
                "last_lap_time_ms": car_last_lap_ms,
                "num_pit_stops": num_pit_stops_car,
                "driver_status": driver_status_car,
                "penalties": penalties_car,
                "current_lap_invalid": 1 if current_lap_invalid_car else 0,
                "grid_position": grid_position_car,
                "safety_car_delta_s": round(car_sc_delta, 3) if car_sc_delta == car_sc_delta else None,
                # 0 is a real gap for the leader. Only an all-zero active field is rewritten below.
                "position_source": "observed_udp" if row_position > 0 else "unavailable",
                "delta_source": "observed_udp",
            }
        )

    # ── Derive position / deltas when UDP leaves them unset ──────────────────
    # F1 often sends m_carPosition=0 and delta=0 (restricted telemetry, or some
    # builds). Empty car slots can also hold garbage non-zero positions, so we
    # must only look at active cars (result_status 2=active, 3=finished).
    # Rank by total_distance_m descending; approximate gap ms at ~300 kph.
    _AVG_SPEED_MPS = 83.3
    active = sorted(
        [c for c in cars_progress if c["result_status"] in (2, 3)],
        key=lambda c: float(c["total_distance_m"]),
        reverse=True,
    )
    active_positions_missing = bool(active) and all(int(c["position"]) == 0 for c in active)
    active_deltas_missing = bool(active) and all(int(c["delta_to_leader_ms"]) == 0 for c in active)

    if active and (active_positions_missing or active_deltas_missing):
        if active_positions_missing:
            for rank, c in enumerate(active, start=1):
                c["position"] = rank
                c["position_source"] = "estimated_from_distance"

        if active_deltas_missing:
            leader_dist = float(active[0]["total_distance_m"])
            for c in active:
                dist_gap = leader_dist - float(c["total_distance_m"])
                c["delta_to_leader_ms"] = (
                    int(dist_gap / _AVG_SPEED_MPS * 1000) if dist_gap > 0 else 0
                )
                c["delta_source"] = "estimated_from_distance"
            for i, c in enumerate(active):
                if i == 0:
                    c["delta_to_car_in_front_ms"] = 0
                else:
                    dist_gap = float(active[i - 1]["total_distance_m"]) - float(
                        c["total_distance_m"]
                    )
                    c["delta_to_car_in_front_ms"] = (
                        int(dist_gap / _AVG_SPEED_MPS * 1000) if dist_gap > 0 else 0
                    )

    # Grab updated values for the player's car entry
    player_entry = next(
        (c for c in cars_progress if c["index"] == player_car_index), None
    )
    computed_position = player_entry["position"] if player_entry else player_position
    computed_delta_leader = (
        player_entry["delta_to_leader_ms"] if player_entry else
        _delta_total_ms(player_delta_leader_ms, player_delta_leader_min)
    )
    computed_delta_front = (
        player_entry["delta_to_car_in_front_ms"] if player_entry else
        _delta_total_ms(player_delta_front_ms, player_delta_front_min)
    )

    race_state = {
        "lap_number": current_lap_num,
        "lap_distance": round(lap_distance_m, 3),
        "total_distance": round(total_distance_m, 3),
        "current_lap_time": current_lap_ms,
        "last_lap_time": last_lap_ms,
        "sector": sector,
        "position": computed_position,
        "delta_to_car_in_front": computed_delta_front,
        "delta_to_leader": computed_delta_leader,
        "pit_status": pit_status,
        "num_pit_stops": num_pit_stops,
        "penalties": penalties,
        "warnings": total_warnings,
        "result_status": result_status,
        "driver_status": driver_status,
        "current_lap_invalid": 1 if current_lap_invalid else 0,
        "sector1_time_ms": sector_1_total_ms if sector_1_total_ms > 0 else None,
        "sector2_time_ms": sector_2_total_ms if sector_2_total_ms > 0 else None,
        # Game pit timers: lane time only counts while the timer is active; the stop timer
        # holds the stationary time of the current / last stop.
        "pit_lane_timer_active": pit_lane_timer_active,
        "pit_lane_time_ms": pit_lane_time_ms if pit_lane_timer_active else None,
        "pit_stop_timer_ms": pit_stop_timer_ms if pit_stop_timer_ms > 0 else None,
        "pit_stop_should_serve_pen": pit_stop_should_serve_pen,
        "unserved_drive_through_pens": unserved_drive_through,
        "unserved_stop_go_pens": unserved_stop_go,
    }

    return {
        "lap": {
            "current_ms": int(current_lap_ms),
            "last_ms": int(last_lap_ms),
            "sector_1_ms": int(sector_1_display),
            "sector_2_ms": int(sector_2_display),
            "sector_3_ms": int(sector_3_display),
            "current_lap_num": int(current_lap_num),
            "current_sector": int(sector),
            "lap_distance_m": round(lap_distance_m, 2),
            "total_distance_m": round(total_distance_m, 2),
            "car_position": computed_position,
            "result_status": result_status,
            "speed_trap_fastest_kph": round(speed_trap_fastest_speed, 2),
        },
        "cars_progress": cars_progress,
        "race_state": race_state,
    }


def _parse_car_status(packet: bytes, player_car_index: int, layout: UdpLayout) -> Optional[Dict[str, Any]]:
    need = PACKET_HEADER_SIZE + layout.max_cars * layout.car_status_size
    if len(packet) < need:
        return None

    compound_off = layout.status_compound_offset
    cars_compounds: List[Dict[str, int]] = []
    for car_idx in range(layout.max_cars):
        car_offset = PACKET_HEADER_SIZE + car_idx * layout.car_status_size
        if len(packet) < car_offset + compound_off + 3:
            continue
        actual_compound = int(packet[car_offset + compound_off])
        visual_compound = int(packet[car_offset + compound_off + 1])
        cars_compounds.append(
            {
                "index": car_idx,
                "tyre_compound_actual": actual_compound,
                "tyre_compound_visual": visual_compound,
                "tyres_age_laps": int(packet[car_offset + compound_off + 2]),
                "fuel_in_tank": round(float(struct.unpack_from("<f", packet, car_offset + 5)[0]), 3),
                "fuel_remaining_laps": round(float(struct.unpack_from("<f", packet, car_offset + 13)[0]), 3),
            }
        )

    car_offset = PACKET_HEADER_SIZE + player_car_index * layout.car_status_size
    if len(packet) < car_offset + layout.car_status_size:
        return None

    fuel_mix = int(packet[car_offset + 2])
    front_brake_bias = int(packet[car_offset + 3])
    fuel_in_tank = float(struct.unpack_from("<f", packet, car_offset + 5)[0])
    fuel_capacity = float(struct.unpack_from("<f", packet, car_offset + 9)[0])
    fuel_remaining_laps = float(struct.unpack_from("<f", packet, car_offset + 13)[0])
    actual_compound = int(packet[car_offset + compound_off])
    visual_compound = int(packet[car_offset + compound_off + 1])
    tyres_age_laps = int(packet[car_offset + compound_off + 2])
    vehicle_fia_flags = int(
        struct.unpack_from(
            "<b",
            packet,
            car_offset + layout.status_vehicle_fia_flags_offset,
        )[0]
    )
    engine_power_ice_w = round(
        max(
            0.0,
            float(
                struct.unpack_from(
                    "<f",
                    packet,
                    car_offset + layout.status_engine_power_ice_offset,
                )[0]
            ),
        ),
        1,
    )
    engine_power_mguk_w = round(
        max(
            0.0,
            float(
                struct.unpack_from(
                    "<f",
                    packet,
                    car_offset + layout.status_engine_power_mguk_offset,
                )[0]
            ),
        ),
        1,
    )
    ers_store_energy = float(
        struct.unpack_from("<f", packet, car_offset + layout.status_ers_store_offset)[0]
    )
    ers_deploy_mode = int(packet[car_offset + layout.status_ers_deploy_offset])
    ers_harvested_mguk = float(
        struct.unpack_from("<f", packet, car_offset + layout.status_ers_mguk_offset)[0]
    )
    ers_harvested_mguh = float(
        struct.unpack_from("<f", packet, car_offset + layout.status_ers_mguh_offset)[0]
    )
    ers_deployed_this_lap = float(
        struct.unpack_from("<f", packet, car_offset + layout.status_ers_deployed_offset)[0]
    )
    ers_harvest_limit_per_lap: Optional[float] = None
    if layout.status_ers_harvest_limit_offset >= 0:
        ers_harvest_limit_per_lap = round(
            max(
                0.0,
                float(
                    struct.unpack_from(
                        "<f",
                        packet,
                        car_offset + layout.status_ers_harvest_limit_offset,
                    )[0]
                ),
            ),
            2,
        )
    ers_store_pct = round(_clamp(ers_store_energy / MAX_ERS_STORE_ENERGY_J), 4)

    strategy_data: Dict[str, Any] = {
        "fuel_in_tank": round(max(0.0, fuel_in_tank), 3),
        "fuel_capacity": round(max(0.0, fuel_capacity), 3),
        "fuel_remaining_laps": round(float(fuel_remaining_laps), 3),
        "fuel_mix": fuel_mix,
        "vehicle_fia_flags": vehicle_fia_flags,
        "engine_power_ice_w": engine_power_ice_w,
        "engine_power_mguk_w": engine_power_mguk_w,
        "ers_energy": round(max(0.0, ers_store_energy), 2),
        "ers_deploy_mode": ers_deploy_mode,
        "ers_harvested_mguk": round(max(0.0, ers_harvested_mguk), 3),
        "ers_harvested_mguh": round(max(0.0, ers_harvested_mguh), 3),
        "ers_deployed_this_lap": round(max(0.0, ers_deployed_this_lap), 3),
    }
    if ers_harvest_limit_per_lap is not None:
        strategy_data["ers_harvest_limit_per_lap"] = ers_harvest_limit_per_lap

    tyre_status = {
        "tyre_age_laps": tyres_age_laps,
        "tyre_compound_actual": actual_compound,
        "tyre_compound_visual": visual_compound,
    }

    battery: Dict[str, Any] = {
        "ers_store_energy": strategy_data["ers_energy"],
        "ers_store_pct": ers_store_pct,
        "ers_deploy_mode": ers_deploy_mode,
        "vehicle_fia_flags": vehicle_fia_flags,
        "engine_power_ice_w": engine_power_ice_w,
        "engine_power_mguk_w": engine_power_mguk_w,
        "ers_harvested_mguk": strategy_data["ers_harvested_mguk"],
        "ers_harvested_mguh": strategy_data["ers_harvested_mguh"],
        "ers_deployed_this_lap": strategy_data["ers_deployed_this_lap"],
    }
    if ers_harvest_limit_per_lap is not None:
        battery["ers_harvest_limit_per_lap"] = ers_harvest_limit_per_lap

    # fuel_remaining_laps / m_fuelRemainingLaps is the MFD surplus vs race distance (signed).
    surplus = strategy_data["fuel_remaining_laps"]
    return {
        "fuel": {
            "in_tank": strategy_data["fuel_in_tank"],
            "capacity": strategy_data["fuel_capacity"],
            "fuel_surplus_laps": surplus,
            # Legacy alias; same signed MFD value (not clamped to zero).
            "remaining_laps": surplus,
        },
        "battery": battery,
        "strategy_data": strategy_data,
        "tyre_status": tyre_status,
        "cars_compounds": cars_compounds,
        "car_setup_live": {"brake_bias": front_brake_bias},
    }


def _parse_car_telemetry_2(
    packet: bytes, player_car_index: int, layout: UdpLayout
) -> Optional[Dict[str, Any]]:
    """F1 26 only: overtake mode, active aero, 2026 regulations flag."""
    if layout.packet_format < PACKET_FORMAT_2026:
        return None

    need = PACKET_HEADER_SIZE + layout.max_cars * CAR_TELEMETRY_2_CAR_SIZE
    if len(packet) < need:
        return None

    car_offset = PACKET_HEADER_SIZE + player_car_index * CAR_TELEMETRY_2_CAR_SIZE
    active_aero_mode = int(packet[car_offset + 0])
    active_aero_available = bool(int(packet[car_offset + 1]))
    active_aero_activation_distance = int(struct.unpack_from("<H", packet, car_offset + 2)[0])
    overtake_available = bool(int(packet[car_offset + 4]))
    overtake_active = bool(int(packet[car_offset + 5]))
    overtake_activation_distance = int(struct.unpack_from("<H", packet, car_offset + 6)[0])
    regulations_2026 = bool(int(packet[car_offset + 8]))
    driving_wrong_way = bool(int(packet[car_offset + 9]))

    cars_telemetry_2: List[Dict[str, Any]] = []
    for car_idx in range(layout.max_cars):
        off = PACKET_HEADER_SIZE + car_idx * CAR_TELEMETRY_2_CAR_SIZE
        cars_telemetry_2.append(
            {
                "index": car_idx,
                "active_aero_mode": int(packet[off + 0]),
                "active_aero_available": bool(int(packet[off + 1])),
                "overtake_available": bool(int(packet[off + 4])),
                "overtake_active": bool(int(packet[off + 5])),
                "regulations_2026": bool(int(packet[off + 8])),
                "driving_wrong_way": bool(int(packet[off + 9])),
            }
        )

    return {
        "battery": {
            "active_aero_mode": active_aero_mode,
            "active_aero_available": active_aero_available,
            "active_aero_activation_distance_m": active_aero_activation_distance,
            "overtake_available": overtake_available,
            "overtake_active": overtake_active,
            "overtake_activation_distance_m": overtake_activation_distance,
            "regulations_2026": regulations_2026,
            "driving_wrong_way": driving_wrong_way,
        },
        "cars_telemetry_2": cars_telemetry_2,
    }


def _parse_car_damage(packet: bytes, player_car_index: int, layout: UdpLayout) -> Optional[Dict[str, Any]]:
    car_offset = PACKET_HEADER_SIZE + player_car_index * layout.car_damage_size
    if len(packet) < car_offset + layout.car_damage_size:
        return None

    wear = [round(float(x), 3) for x in struct.unpack_from("<4f", packet, car_offset + 0)]
    damage = list(struct.unpack_from("<4B", packet, car_offset + 16))
    corners_wear = _four_tyres_to_corners(wear)
    corners_dmg = _four_tyres_to_corners(damage)

    front_left_wing = int(packet[car_offset + 28])
    front_right_wing = int(packet[car_offset + 29])
    rear_wing = int(packet[car_offset + 30])
    floor_d = int(packet[car_offset + 31])
    diffuser = int(packet[car_offset + 32])
    sidepod = int(packet[car_offset + 33])
    drs_fault = int(packet[car_offset + 34])
    gearbox_d = int(packet[car_offset + 36])
    engine_d = int(packet[car_offset + 37])

    car_damage = {
        "tyre_damage_fl": corners_dmg["tyre_fl"],
        "tyre_damage_fr": corners_dmg["tyre_fr"],
        "tyre_damage_rl": corners_dmg["tyre_rl"],
        "tyre_damage_rr": corners_dmg["tyre_rr"],
        "front_wing_damage": max(front_left_wing, front_right_wing),
        "front_wing_damage_left": front_left_wing,
        "front_wing_damage_right": front_right_wing,
        "rear_wing_damage": rear_wing,
        "floor_damage": floor_d,
        "diffuser_damage": diffuser,
        "sidepod_damage": sidepod,
        "engine_damage": engine_d,
        "gearbox_damage": gearbox_d,
        "drs_fault": drs_fault,
    }

    tyre_wear_partial = {
        "tyre_wear_fl": corners_wear["tyre_fl"],
        "tyre_wear_fr": corners_wear["tyre_fr"],
        "tyre_wear_rl": corners_wear["tyre_rl"],
        "tyre_wear_rr": corners_wear["tyre_rr"],
    }

    cars_damage: List[Dict[str, Any]] = []
    need_all = PACKET_HEADER_SIZE + layout.max_cars * layout.car_damage_size
    if len(packet) >= need_all:
        for car_idx in range(layout.max_cars):
            off = PACKET_HEADER_SIZE + car_idx * layout.car_damage_size
            cars_damage.append(
                {
                    "index": car_idx,
                    # UDP order RL, RR, FL, FR. 0 is a raw reading, not proof of zero wear.
                    "tyre_wear": [round(float(x), 3) for x in struct.unpack_from("<4f", packet, off)],
                }
            )

    return {"car_damage": car_damage, "tyre_wear_partial": tyre_wear_partial, "cars_damage": cars_damage}


def _parse_car_setup(packet: bytes, player_car_index: int, layout: UdpLayout) -> Optional[Dict[str, Any]]:
    """Player car only (packet 5, 2 Hz). Garage/parc-fermé values; in-race MFD changes also show up here."""
    car_offset = PACKET_HEADER_SIZE + player_car_index * CAR_SETUP_SIZE
    if len(packet) < PACKET_HEADER_SIZE + layout.max_cars * CAR_SETUP_SIZE:
        return None
    # m_nextFrontWingValue follows the per-car array (player-only pit request).
    next_wing_off = PACKET_HEADER_SIZE + layout.max_cars * CAR_SETUP_SIZE
    next_front_wing: Optional[float] = None
    if len(packet) >= next_wing_off + 4:
        next_front_wing = round(float(struct.unpack_from("<f", packet, next_wing_off)[0]), 3)
    (
        front_wing,
        rear_wing,
        on_throttle,
        off_throttle,
        front_camber,
        rear_camber,
        front_toe,
        rear_toe,
        front_susp,
        rear_susp,
        front_arb,
        rear_arb,
        front_height,
        rear_height,
        brake_pressure,
        brake_bias,
        engine_braking,
        p_rl,
        p_rr,
        p_fl,
        p_fr,
        ballast,
        fuel_load,
    ) = struct.unpack_from("<4B4f9B4fBf", packet, car_offset)

    # All-zero rows are sent for cars without a known setup (e.g. hidden AI setups).
    if front_wing == 0 and rear_wing == 0 and brake_bias == 0:
        return None

    return {
        "car_setup": {
            "front_wing": int(front_wing),
            "rear_wing": int(rear_wing),
            "on_throttle_diff": int(on_throttle),
            "off_throttle_diff": int(off_throttle),
            "front_camber": round(float(front_camber), 3),
            "rear_camber": round(float(rear_camber), 3),
            "front_toe": round(float(front_toe), 3),
            "rear_toe": round(float(rear_toe), 3),
            "front_suspension": int(front_susp),
            "rear_suspension": int(rear_susp),
            "front_anti_roll_bar": int(front_arb),
            "rear_anti_roll_bar": int(rear_arb),
            "front_ride_height": int(front_height),
            "rear_ride_height": int(rear_height),
            "brake_pressure": int(brake_pressure),
            "brake_bias": int(brake_bias),
            "engine_braking": int(engine_braking),
            "tyre_pressure_fl": round(float(p_fl), 3),
            "tyre_pressure_fr": round(float(p_fr), 3),
            "tyre_pressure_rl": round(float(p_rl), 3),
            "tyre_pressure_rr": round(float(p_rr), 3),
            "ballast": int(ballast),
            "fuel_load": round(max(0.0, float(fuel_load)), 3),
            "next_front_wing": next_front_wing,
        }
    }


def _decode_participant_name(raw: bytes) -> str:
    nul = raw.find(b"\x00")
    if nul >= 0:
        raw = raw[:nul]
    return raw.decode("utf-8", errors="replace").strip()


def _parse_participants(packet: bytes, layout: UdpLayout) -> Optional[Dict[str, Any]]:
    base = PACKET_HEADER_SIZE
    if len(packet) < base + 1 + layout.max_cars * layout.participant_size:
        return None

    num_active = int(packet[base])
    participants: List[Dict[str, Any]] = []

    for idx in range(layout.max_cars):
        off = base + 1 + idx * layout.participant_size
        if len(packet) < off + layout.participant_size:
            break
        ai = int(packet[off + 0])
        if layout.participant_wide_ids:
            # 2026 format: driverId/networkId/teamId are uint16; myTeam is uint8
            # off+0 aiControlled, off+1-2 driverId, off+3-4 networkId,
            # off+5-6 teamId, off+7 myTeam, off+8 raceNumber, off+9 nationality,
            # off+10..+41 name[32]
            driver_id = int(struct.unpack_from("<H", packet, off + 1)[0])
            team_id = int(struct.unpack_from("<H", packet, off + 5)[0])
            race_number = int(packet[off + 8])
            nationality = int(packet[off + 9])
            name_raw = packet[off + 10 : off + 10 + PARTICIPANT_NAME_LEN]
            your_telemetry = int(packet[off + 10 + PARTICIPANT_NAME_LEN])
        else:
            driver_id = int(packet[off + 1])
            team_id = int(packet[off + 3])
            race_number = int(packet[off + 5])
            nationality = int(packet[off + 6])
            name_raw = packet[off + 7 : off + 7 + PARTICIPANT_NAME_LEN]
            your_telemetry = int(packet[off + 7 + PARTICIPANT_NAME_LEN])
        name = _decode_participant_name(name_raw)

        participants.append(
            {
                "vehicle_idx": idx,
                "driver_id": driver_id,
                "name": name,
                "team_id": team_id,
                "race_number": race_number,
                "nationality": nationality,
                "ai_controlled": ai,
                "your_telemetry": your_telemetry,
            }
        )

    return {"participants": participants, "participants_num_active": num_active}


def _event_code_to_str(code: bytes) -> str:
    return code.decode("ascii", errors="replace").strip()


def _parse_event(packet: bytes) -> Optional[Dict[str, Any]]:
    if len(packet) < PACKET_HEADER_SIZE + 4 + 12:
        return None

    code_raw = packet[PACKET_HEADER_SIZE : PACKET_HEADER_SIZE + 4]
    event_type = _event_code_to_str(code_raw)
    details = packet[PACKET_HEADER_SIZE + 4 : PACKET_HEADER_SIZE + 16]

    vehicle_idx: Optional[int] = None
    other_vehicle_idx: Optional[int] = None
    lap_number: Optional[int] = None
    detail_dict: Dict[str, Any] = {}

    try:
        if event_type == "FTLP":
            vehicle_idx = int(details[0])
            lap_time = float(struct.unpack_from("<f", details, 1)[0])
            detail_dict = {"lap_time_s": lap_time}
        elif event_type == "COLL":
            vehicle_idx = int(details[0])
            other_vehicle_idx = int(details[1])
            if len(details) > 2:
                detail_dict = {"severity": int(details[2])}
        elif event_type == "OVTK":
            vehicle_idx = int(details[0])
            other_vehicle_idx = int(details[1])
        elif event_type == "PENA":
            detail_dict = {
                "penalty_type": int(details[0]),
                "infringement_type": int(details[1]),
                "vehicle_idx": int(details[2]),
                "other_vehicle_idx": int(details[3]),
                "time": int(details[4]),
                "lap_num": int(details[5]),
                "places_gained": int(details[6]),
            }
            vehicle_idx = detail_dict["vehicle_idx"]
            other_vehicle_idx = detail_dict["other_vehicle_idx"]
            lap_number = int(details[5])
        elif event_type == "SCAR":
            detail_dict = {
                "safety_car_type": int(details[0]),
                "event_type": int(details[1]),
            }
        elif event_type == "SPTP":
            vehicle_idx = int(details[0])
            speed = float(struct.unpack_from("<f", details, 1)[0])
            detail_dict = {
                "speed_kph": speed,
                "is_overall_fastest": int(details[5]),
                "is_driver_fastest": int(details[6]),
            }
        elif event_type == "RTMT":
            vehicle_idx = int(details[0])
            detail_dict = {"reason": int(details[1])}
        elif event_type == "RDFL":
            detail_dict = {}
        elif event_type == "TMPT":
            vehicle_idx = int(details[0])
        elif event_type == "FLBK":
            detail_dict = {
                "flashback_frame_identifier": int(struct.unpack_from("<I", details, 0)[0]),
                "flashback_session_time": float(struct.unpack_from("<f", details, 4)[0]),
            }
        else:
            detail_dict = {"raw_hex": details.hex()}
    except (struct.error, IndexError):
        detail_dict = {"raw_hex": details.hex(), "parse_error": True}

    events = {
        "event_type": event_type,
        "vehicle_idx": vehicle_idx,
        "other_vehicle_idx": other_vehicle_idx,
        "lap_number": lap_number,
        "event_details": detail_dict,
    }

    return {"events": events}


def _parse_tyre_sets(packet: bytes, player_car_index: int, layout: UdpLayout) -> Optional[Dict[str, Any]]:
    """F1 26 tyre sets (packet 12) for the player car; other cars' packets are dropped.

    The game sends one car per packet, cycling through the grid. Sets with an
    unknown compound code are kept with ``known_compound`` False so a new code
    is visible instead of silently lost.
    """
    if layout.packet_format < PACKET_FORMAT_2026 or len(packet) < TYRE_SETS_PACKET_SIZE:
        return None
    h = PACKET_HEADER_SIZE
    car_idx = int(packet[h])
    if car_idx != player_car_index or car_idx >= layout.max_cars:
        return None
    sets: List[Dict[str, Any]] = []
    for i in range(TYRE_SETS_COUNT):
        (actual, visual, wear, available, rec_session, life_span, usable_life, lap_delta, fitted) = struct.unpack_from(
            "<BBBBBBBhB", packet, h + 1 + i * TYRE_SET_SIZE
        )
        if actual == 0 and visual == 0:
            continue
        sets.append(
            {
                "set_idx": i,
                "actual_compound": int(actual),
                "visual_compound": int(visual),
                "known_compound": int(actual) in F1_26_TYRE_COMPOUNDS,
                "wear_pct": min(int(wear), 100),
                "available": 1 if available else 0,
                "recommended_session": int(rec_session),
                "life_span_laps": int(life_span),
                "usable_life_laps": int(usable_life),
                "lap_delta_ms": int(lap_delta),
                "fitted": 1 if fitted else 0,
            }
        )
    fitted_idx = int(packet[h + 1 + TYRE_SETS_COUNT * TYRE_SET_SIZE])
    return {
        "tyre_sets": {
            "car_idx": car_idx,
            "fitted_idx": fitted_idx if fitted_idx < TYRE_SETS_COUNT else None,
            "sets": sets,
        }
    }


def _split_time_ms(ms_part: int, minutes: int) -> Optional[int]:
    total = minutes * 60_000 + ms_part
    return total if total > 0 else None


def _parse_lap_positions(packet: bytes, layout: UdpLayout) -> Optional[Dict[str, Any]]:
    """F1 26 Packet 15. Documented size 1231; not treated as proof the live game emits it."""
    if layout.packet_format < PACKET_FORMAT_2026:
        return None
    need = PACKET_HEADER_SIZE + 2 + LAP_POSITIONS_MAX_LAPS * layout.max_cars
    if len(packet) < need:
        return None
    h = PACKET_HEADER_SIZE
    num_laps = min(int(packet[h]), LAP_POSITIONS_MAX_LAPS)
    lap_start = int(packet[h + 1])
    base = h + 2
    positions: List[List[int]] = []
    for i in range(num_laps):
        row_off = base + i * layout.max_cars
        positions.append([int(packet[row_off + j]) for j in range(layout.max_cars)])
    return {
        "lap_positions_segment": {
            "num_laps": num_laps,
            "lap_start": lap_start,
            "positions": positions,
            "grid_laps": LAP_POSITIONS_MAX_LAPS,
            "grid_cars": layout.max_cars,
        }
    }


def _parse_session_history(packet: bytes, layout: UdpLayout) -> Optional[Dict[str, Any]]:
    """F1 26 session history (packet 11) for one car, any car including the player.

    Only completed laps (lap time > 0) are returned; the current partial lap is not.
    A stint ``end_lap`` of None is the set still fitted.
    """
    if layout.packet_format < PACKET_FORMAT_2026 or len(packet) < SESSION_HISTORY_PACKET_SIZE:
        return None
    h = PACKET_HEADER_SIZE
    car_idx, num_laps, num_stints, best_lap, best_s1, best_s2, best_s3 = struct.unpack_from("<7B", packet, h)
    if car_idx >= layout.max_cars:
        return None
    laps: List[Dict[str, Any]] = []
    lap_base = h + 7
    for i in range(min(num_laps, SESSION_HISTORY_LAPS)):
        lap_ms, s1_ms, s1_min, s2_ms, s2_min, s3_ms, s3_min, flags = struct.unpack_from(
            "<IHBHBHBB", packet, lap_base + i * LAP_HISTORY_SIZE
        )
        if lap_ms <= 0:
            continue
        laps.append(
            {
                "lap_number": i + 1,
                "lap_time_ms": int(lap_ms),
                "sector1_ms": _split_time_ms(s1_ms, s1_min),
                "sector2_ms": _split_time_ms(s2_ms, s2_min),
                "sector3_ms": _split_time_ms(s3_ms, s3_min),
                "lap_valid_flags": int(flags),
            }
        )
    stints: List[Dict[str, Any]] = []
    stint_base = lap_base + SESSION_HISTORY_LAPS * LAP_HISTORY_SIZE
    for i in range(min(num_stints, SESSION_HISTORY_STINTS)):
        end_lap, actual, visual = struct.unpack_from("<3B", packet, stint_base + i * STINT_HISTORY_SIZE)
        stints.append(
            {
                "stint_idx": i,
                "end_lap": None if end_lap == STINT_END_CURRENT else int(end_lap),
                "compound_actual": int(actual),
                "compound_visual": int(visual),
            }
        )
    return {
        "session_history": {
            "car_idx": int(car_idx),
            "num_laps": int(num_laps),
            "num_tyre_stints": int(num_stints),
            "best_lap_time_lap_num": int(best_lap),
            "laps": laps,
            "stints": stints,
        }
    }


def _parse_final_classification(packet: bytes, layout: UdpLayout) -> Optional[Dict[str, Any]]:
    """F1 26 final classification (packet 8): one row per classified car, any car including the player."""
    if layout.packet_format < PACKET_FORMAT_2026 or len(packet) < FINAL_CLASSIFICATION_PACKET_SIZE:
        return None
    h = PACKET_HEADER_SIZE
    num_cars = int(packet[h])
    cars: List[Dict[str, Any]] = []
    n = FINAL_CLASSIFICATION_STINTS
    for idx in range(layout.max_cars):
        off = h + 1 + idx * FINAL_CLASSIFICATION_CAR_SIZE
        (position, num_laps, grid, points, pit_stops, result_status, result_reason, best_lap_ms, total_time_s,
         penalties_s, num_penalties, num_stints) = struct.unpack_from("<7BIdBBB", packet, off)
        if position == 0:
            continue
        actual = struct.unpack_from(f"<{n}B", packet, off + 22)
        visual = struct.unpack_from(f"<{n}B", packet, off + 22 + n)
        end_laps = struct.unpack_from(f"<{n}B", packet, off + 22 + 2 * n)
        cars.append(
            {
                "vehicle_idx": idx,
                "position": int(position),
                "num_laps": int(num_laps),
                "grid_position": int(grid),
                "points": int(points),
                "num_pit_stops": int(pit_stops),
                "result_status": int(result_status),
                "result_reason": int(result_reason),
                "best_lap_time_ms": int(best_lap_ms) if best_lap_ms > 0 else None,
                "total_race_time_s": float(total_time_s),
                "penalties_time_s": int(penalties_s),
                "num_penalties": int(num_penalties),
                "num_tyre_stints": int(num_stints),
                "stints": [
                    {
                        "stint_idx": i,
                        "end_lap": None if end_laps[i] == STINT_END_CURRENT else int(end_laps[i]),
                        "compound_actual": int(actual[i]),
                        "compound_visual": int(visual[i]),
                    }
                    for i in range(min(num_stints, n))
                ],
            }
        )
    return {"final_classification": {"num_cars": num_cars, "cars": cars}}


def parse_f1_packet(packet: bytes) -> Optional[Dict[str, Any]]:
    """
    Parse F1 25/26 UDP packets into dashboard state + structured blobs for MySQL ingestion.
    Format is auto-detected from the packet header (m_packetFormat: 2025 vs 2026).
    """
    header = _unpack_header(packet)
    if header is None:
        return None

    layout = _layout_for_packet(packet)
    packet_id = int(header[5])
    player_car_index = int(header[10])
    meta = _header_meta(header)

    parsed: Optional[Dict[str, Any]] = None
    if packet_id == PACKET_ID_MOTION:
        parsed = _parse_motion(packet, player_car_index, layout)
    elif packet_id == PACKET_ID_SESSION:
        parsed = _parse_session(packet)
    elif packet_id == PACKET_ID_LAP_DATA:
        parsed = _parse_lap_data(packet, player_car_index, layout)
    elif packet_id == PACKET_ID_EVENT:
        parsed = _parse_event(packet)
    elif packet_id == PACKET_ID_PARTICIPANTS:
        parsed = _parse_participants(packet, layout)
    elif packet_id == PACKET_ID_CAR_SETUPS:
        parsed = _parse_car_setup(packet, player_car_index, layout)
    elif packet_id == PACKET_ID_CAR_TELEMETRY:
        parsed = _parse_car_telemetry(packet, player_car_index, layout)
    elif packet_id == PACKET_ID_CAR_STATUS:
        parsed = _parse_car_status(packet, player_car_index, layout)
    elif packet_id == PACKET_ID_CAR_DAMAGE:
        parsed = _parse_car_damage(packet, player_car_index, layout)
    elif packet_id == PACKET_ID_CAR_TELEMETRY_2:
        parsed = _parse_car_telemetry_2(packet, player_car_index, layout)
    elif packet_id == PACKET_ID_TYRE_SETS:
        parsed = _parse_tyre_sets(packet, player_car_index, layout)
    elif packet_id == PACKET_ID_MOTION_EX:
        parsed = _parse_motion_ex(packet)
    elif packet_id == PACKET_ID_SESSION_HISTORY:
        parsed = _parse_session_history(packet, layout)
    elif packet_id == PACKET_ID_FINAL_CLASSIFICATION:
        parsed = _parse_final_classification(packet, layout)
    elif packet_id == PACKET_ID_LAP_POSITIONS:
        parsed = _parse_lap_positions(packet, layout)

    if parsed is None:
        return None

    parsed["player_car_index"] = player_car_index
    parsed["packet_id"] = packet_id

    if "participants" in parsed:
        su = int(meta["session_uid"])
        for row in parsed["participants"]:
            row["session_uid"] = su

    # Attach header meta for DB timestamps (all packet types).
    for key, value in meta.items():
        parsed.setdefault(key, value)

    # Timestamp fields expected by user schemas
    st = meta["session_time"]
    if "driver_inputs" in parsed:
        parsed["driver_inputs"]["timestamp"] = st
    if "tyre_data" in parsed:
        parsed["tyre_data"]["timestamp"] = st
    if "strategy_data" in parsed:
        parsed["strategy_data"]["timestamp"] = st
    if "race_state" in parsed:
        parsed["race_state"]["timestamp"] = st
        # One-shot diagnostic: warn once per session when race position stays 0
        # mid-race (lap >= 2) so we can confirm the raw value from the game.
        rs = parsed["race_state"]
        if rs.get("position") == 0 and rs.get("lap_number", 0) >= 2:
            su_key = int(meta.get("session_uid", 0))
            if su_key not in _position_zero_logged:
                _position_zero_logged.add(su_key)
                logger.warning(
                    "LapData position=0 on lap %d (lap_dist=%.0f m). "
                    "Check game UDP settings: ensure Your Telemetry is not "
                    "restricted and that position tracking is enabled.",
                    rs.get("lap_number", 0), rs.get("lap_distance", 0),
                )
    if "car_motion" in parsed:
        parsed["car_motion"]["timestamp"] = st
    if "session_data" in parsed:
        # session_data already has session_uid; add session_time from header for snapshots
        parsed["session_data"]["session_time"] = st
    if "events" in parsed:
        parsed["events"]["timestamp"] = st
    if "car_damage" in parsed:
        parsed["car_damage"]["timestamp"] = st
    if "car_setup" in parsed:
        parsed["car_setup"]["timestamp"] = st

    return parsed


def _drop_timestamp(d: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in d.items() if k != "timestamp"}


def row_for_mysql_table(table: str, parsed: Dict[str, Any], vehicle_idx: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """
    Flatten parsed packet fragment for INSERT into tables defined in
    `database/schema_f1_telemetry_mysql.sql` (column names use frame_id, not frame_identifier).
    `vehicle_idx` defaults to player_car_index from parsed.
    """
    if vehicle_idx is None:
        vehicle_idx = int(parsed.get("player_car_index", 0))

    sid = parsed.get("session_uid")
    st = parsed.get("session_time")
    fid = parsed.get("frame_identifier")

    base = {
        "session_uid": sid,
        "session_time": st,
        "frame_id": fid,
        "vehicle_idx": vehicle_idx,
    }

    if table == "driver_inputs" and "driver_inputs" in parsed:
        return {**base, **_drop_timestamp(parsed["driver_inputs"])}
    if table == "tyre_data" and "tyre_data" in parsed:
        return {**base, **_drop_timestamp(parsed["tyre_data"])}
    if table == "strategy_data" and "strategy_data" in parsed:
        return {**base, **_drop_timestamp(parsed["strategy_data"])}
    if table == "race_state" and "race_state" in parsed:
        return {**base, **_drop_timestamp(parsed["race_state"])}
    if table == "car_motion" and "car_motion" in parsed:
        return {**base, **_drop_timestamp(parsed["car_motion"])}
    if table == "session_data" and "session_data" in parsed:
        row = _drop_timestamp(dict(parsed["session_data"]))
        row["frame_id"] = fid
        return row
    if table == "events" and "events" in parsed:
        ev = parsed["events"]
        row = {
            "session_uid": sid,
            "session_time": st,
            "frame_id": fid,
            "event_type": ev.get("event_type"),
            "vehicle_idx": ev.get("vehicle_idx"),
            "other_vehicle_idx": ev.get("other_vehicle_idx"),
            "lap_number": ev.get("lap_number"),
            "event_details": json.dumps(ev.get("event_details") or {}),
        }
        return row
    if table == "car_damage" and "car_damage" in parsed:
        cd = _drop_timestamp(parsed["car_damage"])
        allowed = (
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
        slim = {k: cd[k] for k in allowed if k in cd}
        return {**base, **slim}
    if table == "car_setup" and "car_setup" in parsed:
        return {**base, **_drop_timestamp(parsed["car_setup"])}
    return None


def participant_rows_for_mysql(parsed: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One dict per car for REPLACE/INSERT into `participants` table."""
    rows = parsed.get("participants")
    if not isinstance(rows, list):
        return []
    out: List[Dict[str, Any]] = []
    for p in rows:
        if not isinstance(p, dict):
            continue
        out.append(
            {
                "session_uid": p.get("session_uid"),
                "vehicle_idx": p.get("vehicle_idx"),
                "driver_id": p.get("driver_id"),
                "name": p.get("name"),
                "team_id": p.get("team_id"),
                "race_number": p.get("race_number"),
                "nationality": p.get("nationality"),
                "ai_controlled": p.get("ai_controlled"),
            }
        )
    return out
