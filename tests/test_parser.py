"""Parser checks on synthetic packets laid out per the F1 25 UDP spec."""
from __future__ import annotations

import json
import struct
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.parser import (  # noqa: E402
    CAR_SETUP_SIZE,
    HEADER_FORMAT,
    LAYOUT_2025,
    PACKET_HEADER_SIZE,
    parse_f1_packet,
)
from telemetry.pg_sink import _flashback_target, parsed_to_pg_rows  # noqa: E402

UID = 1234567
PLAYER = 3


def _header(packet_id: int, *, frame: int = 500, overall: int = 900, fmt: int = 2025) -> bytes:
    return struct.pack(HEADER_FORMAT, fmt, 25, 1, 0, 1, packet_id, UID, 321.5, frame, overall, PLAYER, 255)


def _lap_packet(*, invalid: int, s1_ms: int, s2_ms: int, sector: int = 2) -> bytes:
    size = LAYOUT_2025.lap_data_size
    body = bytearray(size * LAYOUT_2025.max_cars + 2)
    off = PLAYER * size
    struct.pack_into("<II", body, off, 88000, 70000)
    struct.pack_into("<HB", body, off + 8, s1_ms % 60000, s1_ms // 60000)
    struct.pack_into("<HB", body, off + 11, s2_ms % 60000, s2_ms // 60000)
    struct.pack_into("<ff", body, off + 20, 4000.0, 20000.0)
    body[off + 32] = 5
    body[off + 33] = 4
    body[off + 36] = sector
    body[off + 37] = invalid
    return _header(2) + bytes(body)


def _session_packet(zones: list[tuple[float, int]], s2: float, s3: float, track_length: int = 5000) -> bytes:
    body = bytearray(753 - PACKET_HEADER_SIZE)
    struct.pack_into("<H", body, 4, track_length)
    body[6] = 10
    struct.pack_into("<b", body, 7, 0)
    body[18] = len(zones)
    for i, (start, flag) in enumerate(zones):
        struct.pack_into("<fb", body, 19 + i * 5, start, flag)
    struct.pack_into("<ff", body, len(body) - 8, s2, s3)
    return _header(1) + bytes(body)


def _setup_packet() -> bytes:
    body = bytearray(CAR_SETUP_SIZE * LAYOUT_2025.max_cars + 4)
    struct.pack_into(
        "<4B4f9B4fBf",
        body,
        PLAYER * CAR_SETUP_SIZE,
        7, 9, 60, 55,
        -3.0, -1.5, 0.05, 0.2,
        20, 10, 8, 6, 30, 40, 100, 56, 80,
        21.0, 21.5, 23.0, 23.5,
        0, 100.0,
    )
    return _header(5) + bytes(body)


class LapDataTests(unittest.TestCase):
    def test_invalid_flag_and_sector_times(self) -> None:
        parsed = parse_f1_packet(_lap_packet(invalid=1, s1_ms=28123, s2_ms=61500))
        rs = parsed["race_state"]
        self.assertEqual(rs["current_lap_invalid"], 1)
        self.assertEqual(rs["sector1_time_ms"], 28123)
        self.assertEqual(rs["sector2_time_ms"], 61500)
        self.assertEqual(rs["lap_number"], 4)

    def test_unset_sectors_are_null(self) -> None:
        rs = parse_f1_packet(_lap_packet(invalid=0, s1_ms=0, s2_ms=0, sector=0))["race_state"]
        self.assertEqual(rs["current_lap_invalid"], 0)
        self.assertIsNone(rs["sector1_time_ms"])
        self.assertIsNone(rs["sector2_time_ms"])

    def test_race_state_row_reaches_pg(self) -> None:
        rows, meta = parsed_to_pg_rows(parse_f1_packet(_lap_packet(invalid=1, s1_ms=28000, s2_ms=30000)))
        row = dict(rows)["race_state"]
        self.assertEqual(row["current_lap_invalid"], 1)
        self.assertEqual(row["sector2_time_ms"], 30000)
        self.assertEqual(meta["game_version"], 2025)


class SessionTests(unittest.TestCase):
    def test_yellow_zone_rolls_up_to_its_sector(self) -> None:
        # Sector 2 starts at 1500 m, sector 3 at 3500 m on a 5000 m lap (0.3 / 0.7).
        zones = [(0.0, 1), (0.2, 1), (0.4, 3), (0.6, 1), (0.8, 0)]
        sd = parse_f1_packet(_session_packet(zones, 1500.0, 3500.0))["session_data"]
        self.assertEqual((sd["sector1_flag"], sd["sector2_flag"], sd["sector3_flag"]), (1, 3, 1))
        self.assertEqual(sd["sector2_start_m"], 1500.0)
        self.assertEqual(sd["marshal_zones"][2], {"start": 0.4, "flag": 3, "sector": 2})

    def test_zone_spanning_boundary_counts_in_both_sectors(self) -> None:
        zones = [(0.0, 0), (0.25, 3), (0.5, 0)]
        sd = parse_f1_packet(_session_packet(zones, 1500.0, 3500.0))["session_data"]
        self.assertEqual((sd["sector1_flag"], sd["sector2_flag"], sd["sector3_flag"]), (3, 3, 0))

    def test_bad_sector_boundaries_give_no_flags(self) -> None:
        sd = parse_f1_packet(_session_packet([(0.0, 3)], 0.0, 0.0))["session_data"]
        self.assertIsNone(sd["sector2_start_m"])
        self.assertEqual((sd["sector1_flag"], sd["sector2_flag"], sd["sector3_flag"]), (0, 0, 0))

    def test_session_row_and_meta_for_pg(self) -> None:
        parsed = parse_f1_packet(_session_packet([(0.0, 3), (0.5, 1)], 1500.0, 3500.0))
        rows, meta = parsed_to_pg_rows(parsed)
        cond = dict(rows)["session_condition"]
        self.assertEqual(cond["sector1_flag"], 3)
        self.assertEqual(json.loads(cond["marshal_zones"])[0]["flag"], 3)
        self.assertEqual(meta["sector3_start_m"], 3500.0)
        self.assertEqual(meta["game_version"], 2025)


class CarSetupTests(unittest.TestCase):
    def test_player_setup_fields(self) -> None:
        cs = parse_f1_packet(_setup_packet())["car_setup"]
        self.assertEqual(cs["front_wing"], 7)
        self.assertEqual(cs["brake_bias"], 56)
        self.assertEqual(cs["engine_braking"], 80)
        self.assertEqual(cs["tyre_pressure_rl"], 21.0)
        self.assertEqual(cs["tyre_pressure_fr"], 23.5)
        self.assertEqual(cs["fuel_load"], 100.0)

    def test_setup_row_for_pg(self) -> None:
        rows, _ = parsed_to_pg_rows(parse_f1_packet(_setup_packet()))
        row = dict(rows)["car_setup"]
        self.assertEqual(row["vehicle_idx"], PLAYER)
        self.assertEqual(row["session_uid"], UID)
        self.assertEqual(row["rear_wing"], 9)

    def test_empty_setup_is_ignored(self) -> None:
        packet = _header(5) + bytes(CAR_SETUP_SIZE * LAYOUT_2025.max_cars + 4)
        self.assertIsNone(parse_f1_packet(packet))


class FlashbackTests(unittest.TestCase):
    def test_flashback_event_target_time(self) -> None:
        details = struct.pack("<If", 400, 250.5) + bytes(4)
        packet = _header(3) + b"FLBK" + details
        self.assertAlmostEqual(_flashback_target(parse_f1_packet(packet)), 250.5)

    def test_other_events_are_not_flashbacks(self) -> None:
        packet = _header(3) + b"SSTA" + bytes(12)
        self.assertIsNone(_flashback_target(parse_f1_packet(packet)))


if __name__ == "__main__":
    unittest.main()
