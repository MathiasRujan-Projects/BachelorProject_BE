"""Timescale live ingest mapping (no DB writes)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.pg_sink import (  # noqa: E402
    TelemetryPgSink,
    parsed_to_pg_rows,
    to_pg_int32,
    to_pg_session_uid,
)


def _base(**kwargs):
    parsed = {
        "session_uid": 99,
        "session_time": 12.5,
        "frame_identifier": 8,
        "player_car_index": 0,
    }
    parsed.update(kwargs)
    return parsed


class SessionUidTests(unittest.TestCase):
    def test_uint64_overflow_becomes_signed_bigint(self) -> None:
        n = 2**63
        self.assertEqual(to_pg_session_uid(n), n - 2**64)
        self.assertEqual(to_pg_session_uid(99), 99)
        self.assertIsNone(to_pg_session_uid(None))
        self.assertIsNone(to_pg_session_uid(""))

    def test_uid_round_trips_to_unsigned_api_string(self) -> None:
        from telemetry.parser import session_uid_to_api_str, session_uid_to_pg

        n = 18_000_000_000_000_000_000
        pg = to_pg_session_uid(n)
        self.assertEqual(pg, session_uid_to_pg(n))
        self.assertEqual(to_pg_session_uid(pg), pg)
        self.assertEqual(session_uid_to_api_str(pg), str(n))

    def test_status_reports_unsigned_uid_and_opponent_counters(self) -> None:
        sink = TelemetryPgSink(enabled=False, connect_kwargs={})
        sink._last_session_uid = to_pg_session_uid(2**63 + 5)
        status = sink.get_status()
        self.assertEqual(status["session_uid"], str(2**63 + 5))
        self.assertEqual(
            set(status["opponents"]), {"recording", "rows_written", "rows_dropped", "rows_pending"}
        )

    def test_frame_id_uint32(self) -> None:
        self.assertEqual(to_pg_int32(2**31), -(2**31))
        self.assertEqual(to_pg_int32(8), 8)


class MappingTests(unittest.TestCase):
    def test_race_state_uses_pg_table_and_player_index(self) -> None:
        rows, meta = parsed_to_pg_rows(
            _base(
                race_state={
                    "lap_number": 4,
                    "lap_distance": 100.0,
                    "total_distance": 4000.0,
                    "current_lap_time": 61976,
                    "last_lap_time": 90000,
                    "sector": 1,
                    "position": 2,
                    "delta_to_car_in_front": 1247,
                    "delta_to_leader": 1247,
                    "pit_status": 0,
                    "num_pit_stops": 0,
                    "penalties": 0,
                    "warnings": 0,
                    "result_status": 2,
                    "driver_status": 1,
                }
            )
        )
        self.assertEqual(meta["session_uid"], 99)
        self.assertEqual(meta["primary_vehicle_idx"], 0)
        tables = [t for t, _ in rows]
        self.assertEqual(tables, ["race_state"])
        row = rows[0][1]
        self.assertEqual(row["vehicle_idx"], 0)
        self.assertEqual(row["lap_number"], 4)
        self.assertNotIn("track_id", row)

    def test_session_data_maps_to_condition_and_session_meta(self) -> None:
        rows, meta = parsed_to_pg_rows(
            _base(
                session_data={
                    "session_uid": 99,
                    "track_id": 3,
                    "track_length": 5412,
                    "total_laps": 57,
                    "weather": 0,
                    "track_temperature": 42,
                    "air_temperature": 24,
                    "session_type": 10,
                    "session_time_left": 3600,
                    "session_duration": 7200,
                    "safety_car_status": 0,
                }
            )
        )
        self.assertEqual(meta["track_id"], 3)
        self.assertEqual(meta["session_type"], 10)
        self.assertEqual(meta["total_laps_configured"], 57)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "session_condition")
        cond = rows[0][1]
        self.assertNotIn("track_id", cond)
        self.assertNotIn("total_laps", cond)
        self.assertEqual(cond["weather"], 0)

    def test_participants_keep_player_only(self) -> None:
        rows, _meta = parsed_to_pg_rows(
            _base(
                participants=[
                    {
                        "vehicle_idx": 0,
                        "name": "Me",
                        "ai_controlled": 0,
                        "driver_id": 255,
                        "team_id": 255,
                        "race_number": 44,
                        "nationality": 1,
                    },
                    {
                        "vehicle_idx": 1,
                        "name": "AI",
                        "ai_controlled": 1,
                        "driver_id": 1,
                        "team_id": 1,
                        "race_number": 1,
                        "nationality": 1,
                    },
                ]
            )
        )
        participants = [r for t, r in rows if t == "session_participant"]
        self.assertEqual(len(participants), 1)
        prow = participants[0]
        self.assertEqual(prow["vehicle_idx"], 0)
        self.assertEqual(prow["display_name"], "Me")
        self.assertEqual(prow["driver_id"], 255)
        self.assertEqual(prow["team_id"], 255)
        self.assertEqual(prow["race_number"], 44)
        self.assertEqual([r for t, r in rows if t == "driver"],
                         [{"driver_id": 255, "name": "Me", "nationality": 1}])
        self.assertEqual([r for t, r in rows if t == "team"], [{"team_id": 255}])

    def test_network_player_driver_id_is_not_cataloged(self) -> None:
        rows, _meta = parsed_to_pg_rows(
            _base(participants=[{"vehicle_idx": 0, "name": "Me", "ai_controlled": 0,
                                 "driver_id": 65535, "team_id": 3, "race_number": 2}])
        )
        self.assertEqual([t for t, _ in rows], ["team", "session_participant"])
        prow = rows[-1][1]
        self.assertIsNone(prow["driver_id"])
        self.assertEqual(prow["team_id"], 3)

    def test_setup_adjust_emits_on_lap_or_lever_change_only(self) -> None:
        sink = TelemetryPgSink(enabled=False, connect_kwargs={})
        setup = {"brake_bias": 54, "on_throttle_diff": 65, "off_throttle_diff": 50,
                 "front_wing": 8, "rear_wing": 6}
        self.assertEqual(sink.setup_adjust_rows(_base(car_setup=setup), 99), [])

        first = sink.setup_adjust_rows(_base(race_state={"lap_number": 3}), 99)
        self.assertEqual(first, [])
        rows = sink.setup_adjust_rows(_base(car_setup=setup), 99)
        self.assertEqual(len(rows), 1)
        table, row = rows[0]
        self.assertEqual(table, "setup_adjust")
        self.assertEqual((row["lap_number"], row["brake_bias"], row["front_wing"]), (3, 54, 8))

        self.assertEqual(sink.setup_adjust_rows(_base(car_setup=setup), 99), [])
        moved = sink.setup_adjust_rows(_base(car_setup_live={"brake_bias": 56}), 99)
        self.assertEqual(moved[0][1]["brake_bias"], 56)
        next_lap = sink.setup_adjust_rows(_base(race_state={"lap_number": 4}), 99)
        self.assertEqual(next_lap[0][1]["lap_number"], 4)
        self.assertEqual(sink.setup_adjust_rows(_base(race_state={"lap_number": 4}), 99), [])

    def test_same_frame_keeps_tyre_temps_wear_and_compound(self) -> None:
        sink = TelemetryPgSink(enabled=False, connect_kwargs={})
        temps = {"tyre_temp_surface_fl": 80, "tyre_wear_fl": None, "tyre_compound_actual": None}
        wear = {"tyre_wear_fl": 12.0, "tyre_temp_surface_fl": None, "tyre_compound_actual": None}
        compound = {"tyre_compound_actual": 16, "tyre_age_laps": 4, "tyre_wear_fl": None}
        self.assertFalse(sink._is_dup_frame("tyre_state", 99, 0, 8, temps))
        self.assertFalse(sink._is_dup_frame("tyre_state", 99, 0, 8, wear))
        self.assertFalse(sink._is_dup_frame("tyre_state", 99, 0, 8, compound))
        self.assertTrue(sink._is_dup_frame("tyre_state", 99, 0, 8, wear))

    def test_flashback_rewound_frames_are_kept_via_overall_frame(self) -> None:
        sink = TelemetryPgSink(enabled=False, connect_kwargs={})
        self.assertFalse(sink._is_dup_frame("race_state", 99, 0, 1000))
        # After a flashback frame_identifier goes back, overall_frame_identifier keeps growing.
        self.assertFalse(sink._is_dup_frame("race_state", 99, 0, 1001))
        self.assertTrue(sink._is_dup_frame("race_state", 99, 0, 1001))

    def test_car_setup_is_never_deduped(self) -> None:
        sink = TelemetryPgSink(enabled=False, connect_kwargs={})
        self.assertFalse(sink._is_dup_frame("car_setup", 99, 0, 5))
        self.assertFalse(sink._is_dup_frame("car_setup", 99, 0, 5))

    def test_zero_session_uid_is_skipped(self) -> None:
        rows, meta = parsed_to_pg_rows(
            _base(session_uid=0, race_state={"lap_number": 1, "position": 1})
        )
        self.assertEqual(rows, [])
        self.assertEqual(meta["session_uid"], 0)


if __name__ == "__main__":
    unittest.main()
