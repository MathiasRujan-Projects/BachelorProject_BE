"""Phase 8.2 live decision snapshots. No production database connection."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.parser import session_uid_to_pg  # noqa: E402
from telemetry.snapshot_recorder import (  # noqa: E402
    SnapshotRecorder,
    capture_decision_snapshot,
)
from telemetry.strategy_snapshot import build_snapshot  # noqa: E402
from telemetry.strategy_benchmark import PRODUCTION_PATHS, production_fingerprint  # noqa: E402


def _tel(gap_source: str = "observed_udp") -> dict:
    return {
        "provenance": "live",
        "session_uid": 42,
        "session_time": 100.0,
        "player_car_index": 21,
        "cars_progress_session_time": 100.0,
        "cars_compounds_session_time": 100.0,
        "lap": {"current_lap_num": 6},
        "session": {
            "track_id": 19,
            "track_name": "Mexico",
            "total_laps": 71,
            "safety_car_status": 0,
            "pit_rejoin_position": 8,
        },
        "cars_progress": [
            {
                "index": 21,
                "position": 5,
                "position_source": "observed_udp",
                "delta_source": gap_source,
                "delta_to_leader_ms": 4000,
                "delta_to_car_in_front_ms": 900,
                "result_status": 2,
                "last_lap_time_ms": 80000,
                "pit_status": 0,
                "current_lap_num": 6,
            },
            {
                "index": 3,
                "position": 4,
                "position_source": "observed_udp",
                "delta_source": gap_source,
                "delta_to_leader_ms": 3100,
                "delta_to_car_in_front_ms": 700,
                "result_status": 2,
                "last_lap_time_ms": 80100,
                "pit_status": 0,
                "current_lap_num": 5,
            },
        ],
        "cars_compounds": [
            {"index": 21, "tyre_compound_actual": 18, "tyre_compound_visual": 18, "tyres_age_laps": 8, "fuel_in_tank": 40.0},
            {"index": 3, "tyre_compound_actual": 17, "tyre_compound_visual": 17, "tyres_age_laps": 12, "fuel_in_tank": 44.0},
        ],
        "participants": [
            {"vehicle_idx": 21, "your_telemetry": 1, "ai_controlled": 0, "driver_id": 1, "team_id": 2},
            {"vehicle_idx": 3, "your_telemetry": 1, "ai_controlled": 1, "driver_id": 9, "team_id": 4},
        ],
        "future_plan": {"pit_laps": [40]},
    }


class CaptureTests(unittest.TestCase):
    def test_completed_lap_pace_is_used_and_future_plan_is_dropped(self) -> None:
        decision = {"action": "STAY_OUT"}
        before = dict(decision)
        rec = SnapshotRecorder(enabled=True, inline=True)
        stored = []

        class Conn:
            def cursor(self):
                return self

            def execute(self, sql, params=None):
                self.sql = sql
                self.params = params

            def fetchone(self):
                return None

            def close(self):
                pass

        rec.connect = lambda: Conn()
        status = capture_decision_snapshot(
            rec,
            telemetry=_tel(),
            session_uid=42,
            completed_lap=5,
            player_lap_time_ms=79000,
            forecast_brief={"available": True, "lap": 5, "slope_ms_per_lap": 40.0},
            pit_loss={"pit_loss_ms": 20855, "source": "pit_loss_v1", "reliability": "fallback", "n_stops": 0, "track": "Mexico"},
            decision_action=decision["action"],
            total_laps=71,
        )
        self.assertEqual(decision, before)
        self.assertEqual(status, "skipped_absent")
        self.assertFalse(rec.health()["durable"])
        self.assertEqual(rec.health()["table_present"], False)
        # The absent-table path does not keep the payload; rebuild to inspect causality.
        from telemetry.snapshot_recorder import observation_from_live
        from telemetry.strategy_snapshot import build_snapshot

        obs = observation_from_live(_tel(), completed_lap=5, player_lap_time_ms=79000)
        obs["session"]["total_laps"] = 71
        snap = build_snapshot(obs, completed_lap=5, pit_loss_s=20.855, forecast={"source": "phase5", "fresh_pace_ms": None, "current_pace_ms": 79000})
        self.assertEqual(snap["completed_lap"], 5)
        self.assertEqual(snap["player"]["last_lap_time_ms"], 79000)
        self.assertEqual(snap["total_laps"], 71)
        self.assertEqual(snap["track_name"], "Mexico")
        self.assertEqual(snap["reference"]["pit_rejoin_position_game"], 8)
        self.assertNotIn("future_plan", snap)
        self.assertNotIn("pit_laps", str(snap))
        self.assertEqual(snap["opponents"][0]["vehicle_idx"], 3)
        self.assertNotIn(21, [c["vehicle_idx"] for c in snap["opponents"]])

    def test_estimated_gap_is_not_usable(self) -> None:
        from telemetry.snapshot_recorder import observation_from_live
        from telemetry.strategy_snapshot import build_snapshot

        obs = observation_from_live(_tel("estimated_from_distance"), completed_lap=5, player_lap_time_ms=79000)
        snap = build_snapshot(obs, completed_lap=5, pit_loss_s=20.0, forecast={"source": "phase5", "fresh_pace_ms": None, "current_pace_ms": 79000})
        self.assertEqual(snap["player"]["gap_source"], "estimated_from_distance")
        self.assertFalse(snap["opponents"][0]["gap_usable"])

    def test_missing_telemetry_is_insufficient_and_does_not_raise(self) -> None:
        rec = SnapshotRecorder(enabled=True, inline=True, connect=lambda: (_ for _ in ()).throw(RuntimeError("should not connect")))
        # Missing telemetry still submits. Connect is used. Force the failure path by raising.
        status = capture_decision_snapshot(
            rec,
            telemetry=None,
            session_uid=7,
            completed_lap=3,
            player_lap_time_ms=None,
            forecast_brief=None,
            pit_loss=None,
            decision_action="STAY_OUT",
            total_laps=71,
        )
        self.assertEqual(status, "failed")
        self.assertIn("should not connect", rec.last_error or "")
        self.assertEqual(rec.health()["status"], "failing")

    def test_duplicate_lap_is_not_overwritten(self) -> None:
        rows = {}

        class Conn:
            def __init__(self):
                self.rowcount = 1

            def cursor(self):
                return self

            def execute(self, sql, params=None):
                self.sql = sql
                if params and "INSERT" in sql:
                    key = (params["session_uid"], params["completed_lap"])
                    if key in rows:
                        self.rowcount = 0
                    else:
                        rows[key] = params["payload"]
                        self.rowcount = 1

            def fetchone(self):
                return (1,)

            def close(self):
                pass

        rec = SnapshotRecorder(enabled=True, inline=True, connect=Conn)
        first = {"schema_version": "strategy_snapshot_v1", "provenance": "live", "session_uid": 1, "completed_lap": 4, "session_time": 10.0, "payload_marker": "first"}
        # write_snapshot_if_table sends the whole snapshot as payload, not payload_marker.
        # Use the real insert shape.
        snap = {
            "schema_version": "strategy_snapshot_v1",
            "provenance": "live",
            "session_uid": 1,
            "completed_lap": 4,
            "session_time": 10.0,
        }
        self.assertEqual(rec.submit(snap), "inserted")
        snap_later = dict(snap)
        snap_later["session_time"] = 99.0
        self.assertEqual(rec.submit(snap_later), "conflict")
        self.assertEqual(len(rows), 1)
        self.assertIn("10.0", rows[(1, 4)])
        self.assertNotIn("99.0", rows[(1, 4)])

    def test_queue_full_is_a_failure(self) -> None:
        rec = SnapshotRecorder(enabled=True, capacity=1, connect=lambda: None)
        rec._ensure_thread = lambda: None  # type: ignore[method-assign]
        self.assertEqual(rec.submit({"provenance": "live", "completed_lap": 1, "session_uid": 1, "session_time": 1, "schema_version": "strategy_snapshot_v1"}), "queued")
        self.assertEqual(rec.submit({"provenance": "live", "completed_lap": 2, "session_uid": 1, "session_time": 2, "schema_version": "strategy_snapshot_v1"}), "failed")
        self.assertEqual(rec.health()["failed"], 1)
        self.assertEqual(rec.health()["status"], "failing")
        self.assertLessEqual(rec.health()["queue_depth"], 1)

    def test_synthetic_row_never_reaches_the_cursor(self) -> None:
        class Conn:
            def cursor(self):
                raise AssertionError("synthetic")

            def close(self):
                pass

        rec = SnapshotRecorder(enabled=True, inline=True, connect=lambda: Conn())
        self.assertEqual(rec.submit({"provenance": "synthetic", "completed_lap": 1}), "rejected_synthetic")
        self.assertEqual(rec.failed, 1)

    def test_shutdown_drains_the_queue(self) -> None:
        stored = []

        class Conn:
            def cursor(self):
                return self

            def execute(self, sql, params=None):
                if params and "INSERT" in sql:
                    stored.append((params["session_uid"], params["completed_lap"]))
                    self.rowcount = 1

            def fetchone(self):
                return (1,)

            def close(self):
                pass

            rowcount = 1

        rec = SnapshotRecorder(enabled=True, capacity=4, connect=lambda: Conn())
        first = rec.submit({"schema_version": "strategy_snapshot_v1", "provenance": "live", "session_uid": 9, "completed_lap": 1, "session_time": 1.0})
        second = rec.submit({"schema_version": "strategy_snapshot_v1", "provenance": "live", "session_uid": 9, "completed_lap": 2, "session_time": 2.0})
        self.assertEqual(first, "queued")
        self.assertEqual(second, "queued")
        rec.close(timeout_s=3.0)
        self.assertCountEqual(stored, [(9, 1), (9, 2)])
        self.assertEqual(rec.persisted, 2)
        self.assertFalse(rec._thread.is_alive())
        self.assertEqual(rec.submit({"provenance": "live", "completed_lap": 3, "session_uid": 9, "session_time": 3, "schema_version": "strategy_snapshot_v1"}), "failed")

    def test_disabled_recorder_does_not_connect(self) -> None:
        rec = SnapshotRecorder(enabled=False, connect=lambda: (_ for _ in ()).throw(RuntimeError("no")))
        self.assertEqual(rec.submit({"provenance": "live"}), "disabled")
        self.assertEqual(rec.created, 0)

    def test_insert_is_logged_only_after_the_write(self) -> None:
        rows = {}

        class Conn:
            autocommit = True

            def __init__(self):
                self.rowcount = 1

            def cursor(self):
                return self

            def execute(self, sql, params=None):
                if params and "INSERT" in sql:
                    key = (params["session_uid"], params["completed_lap"])
                    if key in rows:
                        self.rowcount = 0
                    else:
                        rows[key] = params
                        self.rowcount = 1
                else:
                    self._found = True

            def fetchone(self):
                return (1,)

            def close(self):
                pass

        rec = SnapshotRecorder(connect=lambda: Conn(), enabled=True, inline=True)
        with self.assertLogs("telemetry.snapshot_recorder", level="INFO") as logs:
            first = capture_decision_snapshot(
                rec, telemetry=_tel(), session_uid=42, completed_lap=1, player_lap_time_ms=79000,
                forecast_brief=None, pit_loss=None, decision_action="STAY_OUT", total_laps=5,
            )
        self.assertEqual(first, "inserted")
        self.assertTrue(any("session=42 lap=1: inserted" in line for line in logs.output))
        with self.assertLogs("telemetry.snapshot_recorder", level="INFO") as again:
            second = capture_decision_snapshot(
                rec, telemetry=_tel(), session_uid=42, completed_lap=1, player_lap_time_ms=79000,
                forecast_brief=None, pit_loss=None, decision_action="STAY_OUT", total_laps=5,
            )
        self.assertEqual(second, "conflict")
        self.assertTrue(any("session=42 lap=1: duplicate" in line for line in again.output))
        self.assertFalse(any(": inserted" in line for line in again.output))

    def test_mexico_unsigned_session_uid_fits_bigint(self) -> None:
        signed = -1161646124062210789
        unsigned = signed + (1 << 64)
        self.assertEqual(session_uid_to_pg(unsigned), signed)
        self.assertEqual(session_uid_to_pg(signed), signed)
        self.assertEqual(session_uid_to_pg(1), 1)
        self.assertEqual(session_uid_to_pg(2**63 - 1), 2**63 - 1)
        self.assertEqual(session_uid_to_pg(2**63), -(2**63))
        self.assertEqual(session_uid_to_pg((1 << 64) - 1), -1)
        self.assertLess(signed, 2**63)
        self.assertGreaterEqual(signed, -(2**63))
        tel = _tel()
        tel["session_uid"] = unsigned
        from telemetry.snapshot_recorder import observation_from_live

        obs = observation_from_live(tel, completed_lap=1, player_lap_time_ms=79000)
        snap = build_snapshot(
            obs,
            completed_lap=1,
            pit_loss_s=20.855,
            forecast={"source": "phase5", "fresh_pace_ms": None, "current_pace_ms": 79000},
        )
        self.assertEqual(snap["session_uid"], signed)
        self.assertLess(snap["session_uid"], 2**63)

    def test_production_decision_files_are_unchanged_except_the_live_hook(self) -> None:
        fp = production_fingerprint(BACKEND)
        changed = []
        for rel in PRODUCTION_PATHS:
            if rel == "telemetry/live_race_engineer.py":
                continue
            text = (BACKEND / rel).read_text(encoding="utf-8")
            self.assertNotIn("snapshot_recorder", text)
            self.assertNotIn("shadow_undercut", text)
            self.assertTrue(fp[rel])
            changed.append(rel)
        self.assertGreaterEqual(len(changed), 5)


class QueueDropTests(unittest.TestCase):
    def _recorder(self) -> SnapshotRecorder:
        rec = SnapshotRecorder(enabled=True, capacity=4, connect=lambda: None)
        rec._ensure_thread = lambda: None  # type: ignore[method-assign]
        return rec

    def _snap(self, session_uid: int, lap: int) -> dict:
        return {
            "schema_version": "strategy_snapshot_v1",
            "provenance": "live",
            "session_uid": session_uid,
            "completed_lap": lap,
            "session_time": float(lap),
        }

    def test_drop_queued_removes_another_session_and_keeps_the_current_one(self) -> None:
        rec = self._recorder()
        self.assertEqual(rec.submit(self._snap(1, 4)), "queued")
        self.assertEqual(rec.submit(self._snap(2, 1)), "queued")
        dropped = rec.drop_queued(session_uid=2)
        self.assertEqual(dropped, 1)
        self.assertEqual(rec.health()["dropped"], 1)
        self.assertEqual(rec.health()["queue_depth"], 1)
        kept = rec._queue.get_nowait()
        self.assertEqual(kept["session_uid"], 2)
        self.assertEqual(kept["completed_lap"], 1)

    def test_drop_queued_without_a_session_clears_the_queue(self) -> None:
        rec = self._recorder()
        rec.submit(self._snap(1, 4))
        self.assertEqual(rec.drop_queued(), 1)
        self.assertEqual(rec.health()["queue_depth"], 0)


if __name__ == "__main__":
    unittest.main()
