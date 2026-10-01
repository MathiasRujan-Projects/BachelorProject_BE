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
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "session_participant")
        prow = rows[0][1]
        self.assertEqual(prow["vehicle_idx"], 0)
        self.assertEqual(prow["display_name"], "Me")
        self.assertNotIn("driver_id", prow)
        self.assertNotIn("team_id", prow)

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
