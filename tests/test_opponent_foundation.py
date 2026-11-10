"""Phase 8.0: opponent UDP foundation. Synthetic fixtures are not proof the game emits a packet."""
from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry import opponent_validation as ov  # noqa: E402
from telemetry.opponent_field import (  # noqa: E402
    EVIDENCE_INVALID,
    EVIDENCE_OBSERVED,
    EVIDENCE_RECONSTRUCTED,
    EVIDENCE_RESTRICTED,
    EVIDENCE_STALE,
    EVIDENCE_UNAVAILABLE,
    neighbours_after_rejoin,
    player_ml_must_not_import,
    snapshot_from_telemetry,
)
from telemetry.parser import (  # noqa: E402
    HEADER_FORMAT,
    LAP_POSITIONS_PACKET_SIZE,
    LAYOUT_2026,
    PACKET_HEADER_SIZE,
    SESSION_2026_SIZE,
    empty_lap_positions,
    merge_lap_positions,
    parse_f1_packet,
)
from telemetry.pg_sink import parsed_to_pg_rows  # noqa: E402
from telemetry.state import TelemetryState  # noqa: E402

UID = 8_800_000_001
UID_B = 8_800_000_002
PLAYER = 21


def _header(packet_id: int, *, uid: int = UID, player: int = PLAYER, t: float = 10.0, frame: int = 10, fmt: int = 2026) -> bytes:
    year = 26 if fmt >= 2026 else 25
    return struct.pack(HEADER_FORMAT, fmt, year, 1, 0, 1, packet_id, uid, t, frame, frame, player, 255)


def _session_2026(*, forecast=None, sc_periods: int = 0, vsc_periods: int = 0, red_periods: int = 0, rejoin: int = 7) -> bytes:
    body = bytearray(SESSION_2026_SIZE - PACKET_HEADER_SIZE)
    body[3] = 50
    struct.pack_into("<H", body, 4, 5000)
    body[6] = 15
    body[13] = 80
    body[18] = 1
    struct.pack_into("<fb", body, 19, 0.0, 1)
    samples = forecast or []
    body[126] = len(samples)
    for i, sample in enumerate(samples):
        off = 127 + i * 8
        struct.pack_into("<BBBbbbbB", body, off, *sample)
    body[653], body[654], body[655] = 18, 24, rejoin
    body[676], body[677], body[678] = sc_periods, vsc_periods, red_periods
    struct.pack_into("<ff", body, 716, 1500.0, 3500.0)
    return _header(1) + bytes(body)


def _lap_positions(*, num_laps: int, lap_start: int, grid: list[list[int]], uid: int = UID, t: float = 10.0, frame: int = 10) -> bytes:
    body = bytearray(2 + 50 * 24)
    body[0] = num_laps
    body[1] = lap_start
    for i, row in enumerate(grid):
        for j, pos in enumerate(row):
            body[2 + i * 24 + j] = pos
    packet = _header(15, uid=uid, t=t, frame=frame) + bytes(body)
    assert len(packet) == LAP_POSITIONS_PACKET_SIZE
    return packet


def _telemetry(*, speeds: dict[int, int], uid: int = UID) -> bytes:
    size = LAYOUT_2026.car_telemetry_size
    body = bytearray(size * LAYOUT_2026.max_cars + 3)
    for idx, speed in speeds.items():
        struct.pack_into("<Hfff", body, idx * size, speed, 0.4, 0.0, 0.1)
        body[idx * size + 15] = 5
        body[idx * size + 18] = 1
    packet = _header(6, uid=uid) + bytes(body)
    assert len(packet) == PACKET_HEADER_SIZE + size * 24 + 3
    return packet


def _telemetry_2(*, overtake_at: int, uid: int = UID) -> bytes:
    size = 10
    body = bytearray(size * 24)
    body[overtake_at * size + 4] = 1
    body[overtake_at * size + 5] = 1
    body[overtake_at * size + 8] = 1
    packet = _header(16, uid=uid) + bytes(body)
    assert len(packet) == 269
    return packet


def _damage(*, wear_at: int, wear: tuple[float, float, float, float], uid: int = UID) -> bytes:
    size = LAYOUT_2026.car_damage_size
    body = bytearray(size * 24)
    struct.pack_into("<4f", body, wear_at * size, *wear)
    packet = _header(10, uid=uid) + bytes(body)
    assert len(packet) == 1133
    return packet


def _event(code: bytes, details: bytes = b"\x00" * 12) -> bytes:
    packet = _header(3) + code + details[:12].ljust(12, b"\x00")
    assert len(packet) == 45
    return packet


class Packet15Tests(unittest.TestCase):
    def test_documented_size_and_24_cars(self) -> None:
        row0 = list(range(1, 25))
        row1 = [24 - i for i in range(24)]
        parsed = parse_f1_packet(_lap_positions(num_laps=2, lap_start=0, grid=[row0, row1]))
        seg = parsed["lap_positions_segment"]
        self.assertEqual(seg["num_laps"], 2)
        self.assertEqual(seg["lap_start"], 0)
        self.assertEqual(seg["positions"][0][0], 1)
        self.assertEqual(seg["positions"][0][23], 24)
        self.assertEqual(seg["positions"][1][PLAYER], 3)

    def test_short_or_wrong_format_is_rejected(self) -> None:
        packet = _lap_positions(num_laps=1, lap_start=0, grid=[[1] * 24])
        self.assertIsNone(parse_f1_packet(packet[:-1]))
        self.assertIsNone(parse_f1_packet(struct.pack("<H", 2025) + packet[2:]))

    def test_zero_means_no_record_and_segments_merge(self) -> None:
        first = {"num_laps": 2, "lap_start": 0, "positions": [[1, 2] + [0] * 22, [2, 1] + [0] * 22]}
        store = merge_lap_positions(None, first, UID)
        self.assertEqual(store["by_lap"][1], {0: 1, 1: 2})
        second = {"num_laps": 2, "lap_start": 50, "positions": [[3] + [0] * 23, [0] * 24]}
        store = merge_lap_positions(store, second, UID)
        self.assertEqual(store["by_lap"][51], {0: 3})
        self.assertNotIn(52, store["by_lap"])
        # A later first-segment packet with 0 for lap 2 removes that lap.
        rewind = {"num_laps": 2, "lap_start": 0, "positions": [[1, 2] + [0] * 22, [0] * 24]}
        store = merge_lap_positions(store, rewind, UID)
        self.assertNotIn(2, store["by_lap"])
        self.assertEqual(store["by_lap"][1], {0: 1, 1: 2})
        self.assertEqual(store["by_lap"][51], {0: 3})

    def test_session_uid_isolation(self) -> None:
        a = merge_lap_positions(None, {"num_laps": 1, "lap_start": 0, "positions": [[5] + [0] * 23]}, UID)
        b = merge_lap_positions(a, {"num_laps": 1, "lap_start": 0, "positions": [[9] + [0] * 23]}, UID_B)
        self.assertEqual(b["session_uid"], UID_B)
        self.assertEqual(b["by_lap"][1], {0: 9})
        self.assertNotIn(5, b["by_lap"][1].values())


class SessionExtrasTests(unittest.TestCase):
    def test_forecast_and_period_counts_are_live_only(self) -> None:
        packet = _session_2026(
            forecast=[(15, 5, 3, 28, 0, 22, 2, 40), (15, 10, 4, 26, 1, 20, 1, 80)],
            sc_periods=2,
            vsc_periods=1,
            red_periods=0,
        )
        parsed = parse_f1_packet(packet)
        session = parsed["session"]
        self.assertEqual(session["num_safety_car_periods"], 2)
        self.assertEqual(session["num_virtual_safety_car_periods"], 1)
        self.assertEqual(session["num_red_flag_periods"], 0)
        self.assertEqual(session["weather_forecast"][0]["rain_percentage"], 40)
        self.assertEqual(session["weather_forecast"][1]["weather"], 4)
        self.assertNotIn("weather_forecast", parsed["session_data"])
        self.assertNotIn("num_safety_car_periods", parsed["session_data"])
        self.assertEqual(parsed["session_data"]["pit_rejoin_position"], 7)
        rows, _ = parsed_to_pg_rows(parsed)
        cond = dict(rows)["session_condition"]
        self.assertNotIn("weather_forecast", cond)
        self.assertEqual(cond["pit_rejoin_position"], 7)


class AllCarSlotTests(unittest.TestCase):
    def test_lap_data_24_slots(self) -> None:
        cars = {i: ov.CarFrame(3, 90_000 + i, (i % 22) + 1, pit_status=1 if i == 7 else 0) for i in range(24)}
        parsed = parse_f1_packet(ov.lap_data_packet(UID, 10.0, 10, PLAYER, cars, 10))
        rows = parsed["cars_progress"]
        self.assertEqual(len(rows), 24)
        self.assertEqual({r["index"] for r in rows}, set(range(24)))
        self.assertEqual(rows[7]["pit_status"], 1)
        self.assertIn("penalties", rows[0])
        self.assertIn("safety_car_delta_s", rows[0])
        self.assertEqual(rows[3]["position_source"], "observed_udp")

    def test_leader_zero_gap_stays_observed(self) -> None:
        size = LAYOUT_2026.lap_data_size
        body = bytearray(size * LAYOUT_2026.max_cars + 2)
        for idx, pos, delta in ((0, 1, 0), (1, 2, 1500)):
            off = idx * size
            body[off + 32] = pos
            body[off + 33] = 4
            body[off + 45] = 2
            struct.pack_into("<H", body, off + 17, delta)
            struct.pack_into("<f", body, off + 24, 10000.0 - idx * 100.0)
        rows = {r["index"]: r for r in parse_f1_packet(_header(2) + bytes(body))["cars_progress"]}
        self.assertEqual((rows[0]["delta_to_leader_ms"], rows[0]["delta_source"]), (0, "observed_udp"))
        self.assertEqual((rows[1]["delta_to_leader_ms"], rows[1]["delta_source"]), (1500, "observed_udp"))
        self.assertEqual(rows[0]["position_source"], "observed_udp")

    def test_inactive_slots_are_not_opponents(self) -> None:
        snap = snapshot_from_telemetry(
            {
                "session_time": 5.0,
                "player_car_index": PLAYER,
                "cars_progress": [
                    {"index": 1, "position": 1, "result_status": 2, "position_source": "observed_udp", "delta_source": "observed_udp", "delta_to_leader_ms": 0},
                    {"index": 23, "position": 0, "result_status": 0, "position_source": "unavailable", "delta_source": "observed_udp"},
                ],
                "cars_telemetry": [{"index": i, "speed": 0} for i in range(24)],
            }
        )
        self.assertEqual([c["vehicle_idx"] for c in snap["cars"]], [1])

    def test_reconstructed_position_is_labelled(self) -> None:
        cars = {i: ov.CarFrame(2, 90_000, 0, lap_distance=100.0 + i) for i in range(4)}
        for c in cars.values():
            c.result_status = 2
        parsed = parse_f1_packet(ov.lap_data_packet(UID, 10.0, 10, PLAYER, cars, 10))
        active = [r for r in parsed["cars_progress"] if r["result_status"] == 2]
        self.assertTrue(all(r["position_source"] == "estimated_from_distance" for r in active))
        self.assertTrue(all(r["delta_source"] == "estimated_from_distance" for r in active))

    def test_status_telemetry_damage_and_telemetry2_24_slots(self) -> None:
        tyres = {i: (18, 18, i) for i in range(24)}
        status = parse_f1_packet(ov.car_status_packet(UID, 10.0, 10, PLAYER, tyres, 10))["cars_compounds"]
        self.assertEqual(len(status), 24)
        self.assertEqual(status[11]["tyres_age_laps"], 11)
        self.assertIn("fuel_in_tank", status[0])
        tel = parse_f1_packet(_telemetry(speeds={0: 310, 7: 250, PLAYER: 280}))
        self.assertEqual(len(tel["cars_telemetry"]), 24)
        self.assertEqual(tel["cars_telemetry"][7]["speed"], 250)
        self.assertEqual(tel["speed"], 280)
        t2 = parse_f1_packet(_telemetry_2(overtake_at=7))
        self.assertEqual(len(t2["cars_telemetry_2"]), 24)
        self.assertTrue(t2["cars_telemetry_2"][7]["overtake_active"])
        self.assertFalse(t2["battery"]["overtake_active"])
        dmg = parse_f1_packet(_damage(wear_at=7, wear=(12.5, 13.0, 11.0, 11.5)))
        self.assertEqual(len(dmg["cars_damage"]), 24)
        self.assertEqual(dmg["cars_damage"][7]["tyre_wear"][0], 12.5)

    def test_high_frequency_opponent_arrays_are_not_persisted(self) -> None:
        for packet in (
            _telemetry(speeds={7: 200}),
            _telemetry_2(overtake_at=7),
            _damage(wear_at=7, wear=(1.0, 1.0, 1.0, 1.0)),
        ):
            rows, _ = parsed_to_pg_rows(parse_f1_packet(packet))
            if rows:
                self.assertEqual({r["vehicle_idx"] for _, r in rows}, {PLAYER})


class EventAndHistoryTests(unittest.TestCase):
    def test_red_flag_and_teammate_pits(self) -> None:
        rdfl = parse_f1_packet(_event(b"RDFL"))["events"]
        self.assertEqual(rdfl["event_type"], "RDFL")
        tmpt = parse_f1_packet(_event(b"TMPT", bytes([7]) + bytes(11)))["events"]
        self.assertEqual((tmpt["event_type"], tmpt["vehicle_idx"]), ("TMPT", 7))

    def test_scar_still_parsed(self) -> None:
        ev = parse_f1_packet(_event(b"SCAR", bytes([2, 0]) + bytes(10)))["events"]
        self.assertEqual(ev["event_details"]["safety_car_type"], 2)

    def test_session_history_cycles_into_live_state_without_raw_key(self) -> None:
        state = TelemetryState()
        p1 = ov.session_history_packet(UID, 10.0, 10, PLAYER, 0, [(90_000, 30_000, 30_000, 30_000, 0x0F)], [(255, 18, 18)], 10)
        p2 = ov.session_history_packet(UID, 11.0, 11, PLAYER, 7, [(91_000, 31_000, 30_000, 30_000, 0x0F)], [(255, 17, 17)], 11)
        state.update(parse_f1_packet(p1))
        state.update(parse_f1_packet(p2))
        latest = state.get_latest()
        self.assertNotIn("session_history", latest)
        self.assertEqual(set(latest["session_history_by_car"]), {0, 7})
        self.assertEqual(latest["session_history_by_car"][7]["stints"][0]["compound_actual"], 17)

    def test_flashback_event_still_has_target_time(self) -> None:
        packet = ov.flashback_packet(UID, 40.0, 40, PLAYER, 12.5, 40)
        ev = parse_f1_packet(packet)["events"]
        self.assertEqual(ev["event_type"], "FLBK")
        self.assertAlmostEqual(ev["event_details"]["flashback_session_time"], 12.5)


class LiveStateTests(unittest.TestCase):
    def test_lap_positions_merge_and_uid_reset(self) -> None:
        state = TelemetryState()
        state.update(parse_f1_packet(_lap_positions(num_laps=1, lap_start=0, grid=[[1] + [0] * 23], uid=UID)))
        state.update(parse_f1_packet(_lap_positions(num_laps=1, lap_start=50, grid=[[2] + [0] * 23], uid=UID)))
        latest = state.get_latest()
        self.assertEqual(latest["lap_positions"]["by_lap"][1][0], 1)
        self.assertEqual(latest["lap_positions"]["by_lap"][51][0], 2)
        state.update(parse_f1_packet(_lap_positions(num_laps=1, lap_start=0, grid=[[9] + [0] * 23], uid=UID_B)))
        latest = state.get_latest()
        self.assertEqual(latest["lap_positions"]["session_uid"], UID_B)
        self.assertNotIn(51, latest["lap_positions"]["by_lap"])
        self.assertEqual(latest["lap_positions"]["by_lap"][1][0], 9)

    def test_flashback_drops_cached_history_and_lap_positions(self) -> None:
        state = TelemetryState()
        history = ov.session_history_packet(
            UID, 10.0, 10, PLAYER, 0, [(90_000, 30_000, 30_000, 30_000, 0x0F)], [(255, 18, 18)], 10
        )
        state.update(parse_f1_packet(history))
        state.update(parse_f1_packet(_lap_positions(num_laps=1, lap_start=0, grid=[[1] + [0] * 23])))
        state.update(parse_f1_packet(ov.flashback_packet(UID, 40.0, 40, PLAYER, 12.5, 40)))
        latest = state.get_latest()
        self.assertEqual(latest["session_history_by_car"], {})
        self.assertEqual(latest["lap_positions"]["by_lap"], {})
        self.assertEqual(latest["events"]["event_type"], "FLBK")

    def test_source_times_and_frame_identifiers(self) -> None:
        state = TelemetryState()
        state.update(parse_f1_packet(ov.lap_data_packet(UID, 10.0, 10, PLAYER, {0: ov.CarFrame(2, 90_000, 1)}, 10)))
        state.update(parse_f1_packet(ov.car_status_packet(UID, 12.0, 12, PLAYER, {0: (18, 18, 4)}, 12)))
        latest = state.get_latest()
        self.assertEqual(latest["cars_progress_session_time"], 10.0)
        self.assertEqual(latest["cars_compounds_session_time"], 12.0)
        self.assertEqual(latest["frame_identifier"], 12)


class FieldSnapshotTests(unittest.TestCase):
    def test_restricted_wear_is_not_zero(self) -> None:
        snap = snapshot_from_telemetry(
            {
                "session_time": 20.0,
                "cars_progress_session_time": 20.0,
                "player_car_index": PLAYER,
                "participants": [{"vehicle_idx": 7, "your_telemetry": 0, "ai_controlled": 0, "team_id": 1, "driver_id": 2}],
                "cars_progress": [{"index": 7, "position": 3, "result_status": 2, "position_source": "udp", "delta_source": "udp", "delta_to_leader_ms": 900}],
                "cars_compounds": [{"index": 7, "tyre_compound_actual": 18, "tyre_compound_visual": 18, "tyres_age_laps": 6, "fuel_in_tank": 0.0}],
                "cars_damage": [{"index": 7, "tyre_wear": [0.0, 0.0, 0.0, 0.0]}],
            }
        )
        car = snap["cars"][0]
        self.assertIsNone(car["tyre_wear"])
        self.assertIsNone(car["fuel_in_tank"])
        self.assertEqual(car["evidence"]["tyre_wear"]["category"], EVIDENCE_RESTRICTED)
        self.assertEqual(car["evidence"]["fuel"]["category"], EVIDENCE_RESTRICTED)
        self.assertEqual(car["compound_actual"], 18)
        self.assertEqual(car["gap_source"], "observed_udp")
        self.assertTrue(car["gap_usable"])
        self.assertEqual(car["strategy_gap_to_leader_ms"], 900)

    def test_unknown_compound_zero_is_invalid_not_c0(self) -> None:
        snap = snapshot_from_telemetry(
            {
                "session_time": 20.0,
                "player_car_index": PLAYER,
                "cars_progress": [{"index": 1, "position": 2, "result_status": 2, "position_source": "udp", "delta_source": "udp"}],
                "cars_compounds": [{"index": 1, "tyre_compound_actual": 0, "tyre_compound_visual": 0, "tyres_age_laps": 0}],
            }
        )
        car = snap["cars"][0]
        self.assertIsNone(car["compound_actual"])
        self.assertEqual(car["evidence"]["compound"]["category"], EVIDENCE_INVALID)
        self.assertEqual(car["tyre_age_laps"], 0)
        self.assertEqual(car["evidence"]["tyre_age"]["category"], EVIDENCE_OBSERVED)

    def test_stale_and_reconstructed_and_missing(self) -> None:
        snap = snapshot_from_telemetry(
            {
                "session_time": 40.0,
                "player_car_index": PLAYER,
                "cars_progress_session_time": 10.0,
                "cars_compounds_session_time": 39.0,
                "cars_progress": [
                    {
                        "index": 3,
                        "position": 4,
                        "result_status": 2,
                        "position_source": "distance_rank",
                        "delta_source": "distance_rank",
                        "delta_to_leader_ms": 1200,
                    }
                ],
                "cars_compounds": [{"index": 3, "tyre_compound_actual": 17, "tyre_compound_visual": 17, "tyres_age_laps": 8, "fuel_in_tank": 40.0}],
                "participants": [{"vehicle_idx": 3, "your_telemetry": 1, "ai_controlled": 1}],
            }
        )
        car = snap["cars"][0]
        self.assertEqual(car["evidence"]["progress"]["category"], EVIDENCE_STALE)
        self.assertEqual(car["evidence"]["position"]["category"], EVIDENCE_RECONSTRUCTED)
        self.assertEqual(car["evidence"]["gap"]["category"], EVIDENCE_RECONSTRUCTED)
        self.assertEqual(car["gap_source"], "estimated_from_distance")
        self.assertFalse(car["gap_usable"])
        self.assertIsNone(car["strategy_gap_to_leader_ms"])
        self.assertEqual(car["delta_to_leader_ms"], 1200)
        self.assertEqual(car["evidence"]["fuel"]["category"], EVIDENCE_OBSERVED)
        empty = snapshot_from_telemetry({"session_time": 1.0, "player_car_index": PLAYER})
        self.assertEqual(empty["cars"], [])
        self.assertEqual(empty["coverage"]["opponent_cars"], 0)

    def test_player_slot_excluded_and_neighbours_are_observed_order(self) -> None:
        snap = snapshot_from_telemetry(
            {
                "session_time": 5.0,
                "player_car_index": PLAYER,
                "cars_progress": [
                    {"index": PLAYER, "position": 2, "result_status": 2, "position_source": "udp", "delta_source": "udp"},
                    {"index": 4, "position": 1, "result_status": 2, "position_source": "udp", "delta_source": "udp"},
                    {"index": 8, "position": 3, "result_status": 2, "position_source": "udp", "delta_source": "udp"},
                ],
            }
        )
        self.assertEqual([c["vehicle_idx"] for c in snap["cars"]], [4, 8])
        n = neighbours_after_rejoin(snap, 2)
        self.assertEqual(n["ahead"]["vehicle_idx"], 4)
        self.assertEqual(n["behind"]["vehicle_idx"], 8)
        self.assertEqual(n["evidence"]["category"], EVIDENCE_OBSERVED)

    def test_unknown_wear_without_participants_is_not_zero(self) -> None:
        snap = snapshot_from_telemetry(
            {
                "session_time": 5.0,
                "player_car_index": PLAYER,
                "cars_progress": [{"index": 1, "position": 1, "result_status": 2, "position_source": "udp", "delta_source": "udp"}],
                "cars_damage": [{"index": 1, "tyre_wear": [0.0, 0.0, 0.0, 0.0]}],
            }
        )
        car = snap["cars"][0]
        self.assertIsNone(car["tyre_wear"])
        self.assertEqual(car["evidence"]["tyre_wear"]["category"], EVIDENCE_UNAVAILABLE)


class GapPathTests(unittest.TestCase):
    def _lap_packet(self, *, leader_delta: int = 0, other_delta: int = 1500, t: float = 30.0) -> bytes:
        size = LAYOUT_2026.lap_data_size
        body = bytearray(size * LAYOUT_2026.max_cars + 2)
        for idx, pos, delta in ((0, 1, leader_delta), (3, 2, other_delta)):
            off = idx * size
            body[off + 32] = pos
            body[off + 33] = 4
            body[off + 45] = 2
            struct.pack_into("<H", body, off + 17, delta)
            struct.pack_into("<f", body, off + 24, 8000.0 - idx * 50.0)
        return _header(2, t=t, frame=30) + bytes(body)

    def test_fresh_udp_gap_survives_state_and_snapshot(self) -> None:
        state = TelemetryState()
        state.update(parse_f1_packet(self._lap_packet()))
        latest = state.get_latest()
        self.assertEqual(latest["cars_progress_session_time"], 30.0)
        raw = next(r for r in latest["cars_progress"] if r["index"] == 3)
        self.assertEqual(raw["delta_source"], "observed_udp")
        self.assertEqual(raw["delta_to_leader_ms"], 1500)
        leader = next(r for r in latest["cars_progress"] if r["index"] == 0)
        self.assertEqual((leader["delta_to_leader_ms"], leader["delta_source"]), (0, "observed_udp"))
        snap = snapshot_from_telemetry(latest)
        car = next(c for c in snap["cars"] if c["vehicle_idx"] == 3)
        self.assertEqual(car["gap_source"], "observed_udp")
        self.assertTrue(car["gap_usable"])
        self.assertEqual(car["strategy_gap_to_leader_ms"], 1500)
        self.assertEqual(car["delta_to_car_in_front_ms"], 0)

    def test_number_without_provenance_is_not_relabelled_observed(self) -> None:
        snap = snapshot_from_telemetry(
            {
                "session_time": 12.0,
                "cars_progress_session_time": 12.0,
                "player_car_index": PLAYER,
                "cars_progress": [
                    {
                        "index": 4,
                        "position": 3,
                        "result_status": 2,
                        "delta_to_leader_ms": 2200,
                        "delta_to_car_in_front_ms": 400,
                    }
                ],
            }
        )
        car = snap["cars"][0]
        self.assertEqual(car["gap_source"], "unavailable")
        self.assertEqual(car["position_source"], "unavailable")
        self.assertFalse(car["gap_usable"])
        self.assertIsNone(car["strategy_gap_to_leader_ms"])
        self.assertEqual(car["delta_to_leader_ms"], 2200)

    def test_stale_observed_gap_is_not_strategy_eligible(self) -> None:
        snap = snapshot_from_telemetry(
            {
                "session_time": 40.0,
                "cars_progress_session_time": 10.0,
                "player_car_index": PLAYER,
                "cars_progress": [
                    {
                        "index": 4,
                        "position": 2,
                        "result_status": 2,
                        "position_source": "observed_udp",
                        "delta_source": "observed_udp",
                        "delta_to_leader_ms": 800,
                        "delta_to_car_in_front_ms": 800,
                    }
                ],
            }
        )
        car = snap["cars"][0]
        self.assertEqual(car["gap_source"], "observed_udp")
        self.assertEqual(car["evidence"]["progress"]["category"], EVIDENCE_STALE)
        self.assertFalse(car["gap_usable"])
        self.assertIsNone(car["strategy_gap_to_leader_ms"])

    def test_new_session_does_not_keep_the_previous_grid(self) -> None:
        state = TelemetryState()
        state.update(parse_f1_packet(self._lap_packet()))
        state.update({"session_uid": UID_B, "session_time": 1.0, "session": {"session_type": 15, "total_laps": 5, "track_id": 19}})
        latest = state.get_latest()
        self.assertEqual(latest["session_uid"], UID_B)
        self.assertEqual(latest["cars_progress"], [])
        self.assertIsNone(latest.get("cars_progress_session_time"))

    def test_player_index_change_does_not_drop_the_grid(self) -> None:
        state = TelemetryState()
        state.update(parse_f1_packet(self._lap_packet()))
        state.update({"session_uid": UID, "session_time": 31.0, "player_car_index": 0})
        latest = state.get_latest()
        self.assertEqual(latest["player_car_index"], 0)
        self.assertEqual(next(r for r in latest["cars_progress"] if r["index"] == 3)["delta_source"], "observed_udp")


class IsolationTests(unittest.TestCase):
    def test_player_ml_modules_do_not_import_opponent_field(self) -> None:
        needle = "opponent_field"
        offenders = []
        for name in player_ml_must_not_import():
            path = BACKEND / "telemetry" / name
            if not path.exists():
                continue
            text = path.read_text(encoding="utf-8")
            if needle in text:
                offenders.append(name)
        self.assertEqual(offenders, [])

    def test_empty_store_helper(self) -> None:
        self.assertEqual(empty_lap_positions(3)["session_uid"], 3)


if __name__ == "__main__":
    unittest.main()
