from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from telemetry.parser import PACKET_ID_SESSION, TRACK_ID_TO_NAME
from telemetry.session_lifecycle import reset_lifecycle
from telemetry.state import TelemetryState
from telemetry.userdb.hooks import register_recorder
from telemetry.userdb.db import apply_schema, open_connection
from telemetry.userdb.recorder import UserdbRecorder

BACKEND = Path(__file__).resolve().parents[1]
MONZA = next(tid for tid, name in TRACK_ID_TO_NAME.items() if "Monza" in name)
SPA = next(tid for tid, name in TRACK_ID_TO_NAME.items() if name.startswith("Spa"))


def _seed(path: Path) -> None:
    subprocess.run(
        [sys.executable, "scripts/seed_user_mathias.py", "--path", str(path)],
        cwd=BACKEND,
        check=True,
        capture_output=True,
    )


class UserdbLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_lifecycle()

    def test_prior_uid_interrupted_in_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user.sqlite"
            _seed(path)
            conn = open_connection(path)
            apply_schema(conn)
            user_id = conn.execute("SELECT id FROM users WHERE username = 'mathias'").fetchone()["id"]
            conn.close()

            rec = UserdbRecorder(
                db_path=path,
                user_id=user_id,
                username="mathias",
                player_every_n=1,
                opponent_every_n=1,
                queue_max=500,
                batch_ms=10,
                batch_rows=10,
            )
            rec.start()
            register_recorder(rec)
            state = TelemetryState()
            old_uid = "1001"
            new_uid = "2002"
            state.update(
                {
                    "packet_id": PACKET_ID_SESSION,
                    "session_uid": old_uid,
                    "player_car_index": 5,
                    "session_data": {"track_id": MONZA, "session_type": 10, "total_laps": 53},
                }
            )
            state.update(
                {
                    "packet_id": PACKET_ID_SESSION,
                    "session_uid": new_uid,
                    "player_car_index": 7,
                    "session_data": {"track_id": SPA, "session_type": 10, "total_laps": 44},
                }
            )
            time.sleep(0.3)
            rec.stop()
            register_recorder(None)

            conn = open_connection(path)
            old_row = conn.execute(
                "SELECT outcome, ended_at FROM race_sessions WHERE user_id = ? AND session_uid = ?",
                (user_id, old_uid),
            ).fetchone()
            new_row = conn.execute(
                "SELECT outcome, player_car_idx, total_laps, ended_at FROM race_sessions WHERE user_id = ? AND session_uid = ?",
                (user_id, new_uid),
            ).fetchone()
            self.assertIsNotNone(old_row)
            self.assertEqual(old_row["outcome"], "interrupted")
            self.assertIsNotNone(old_row["ended_at"])
            self.assertIsNotNone(new_row)
            self.assertEqual(new_row["player_car_idx"], 7)
            self.assertEqual(new_row["total_laps"], 44)
            self.assertIsNone(new_row["ended_at"])
            conn.close()

    def test_reopen_finalized_uid_clears_ended_at(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user.sqlite"
            _seed(path)
            conn = open_connection(path)
            apply_schema(conn)
            user_id = conn.execute("SELECT id FROM users WHERE username = 'mathias'").fetchone()["id"]
            conn.close()

            rec = UserdbRecorder(
                db_path=path,
                user_id=user_id,
                username="mathias",
                player_every_n=1,
                opponent_every_n=1,
                queue_max=500,
                batch_ms=10,
                batch_rows=10,
            )
            rec.start()
            uid = "9999"
            rec._on_lifecycle_event(
                "session_confirmed",
                {"session_uid": uid, "track_id": MONZA, "player_car_idx": 2, "total_laps": 50},
            )
            rec._on_lifecycle_event("session_ended", {"session_uid": uid})
            time.sleep(0.15)
            rec._on_lifecycle_event(
                "session_confirmed",
                {"session_uid": uid, "track_id": MONZA, "player_car_idx": 2, "total_laps": 50},
            )
            time.sleep(0.15)
            rec.stop()

            conn = open_connection(path)
            row = conn.execute(
                "SELECT outcome, ended_at FROM race_sessions WHERE user_id = ? AND session_uid = ?",
                (user_id, uid),
            ).fetchone()
            self.assertEqual(row["outcome"], "live")
            self.assertIsNone(row["ended_at"])
            conn.close()

    def test_total_laps_from_session_packet_not_current_lap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user.sqlite"
            _seed(path)
            conn = open_connection(path)
            user_id = conn.execute("SELECT id FROM users WHERE username = 'mathias'").fetchone()["id"]
            conn.close()

            rec = UserdbRecorder(
                db_path=path,
                user_id=user_id,
                username="mathias",
                player_every_n=1,
                opponent_every_n=1,
                queue_max=500,
                batch_ms=10,
                batch_rows=10,
            )
            rec.start()
            uid = "777"
            rec._on_lifecycle_event(
                "session_confirmed",
                {"session_uid": uid, "track_id": MONZA, "player_car_idx": 0, "total_laps": 52},
            )
            rec.offer(
                {
                    "session_uid": uid,
                    "player_car_index": 0,
                    "frame_identifier": 1,
                    "session_data": {"total_laps": 52},
                    "race_state": {"lap_number": 3},
                }
            )
            time.sleep(0.2)
            rec.stop()

            conn = open_connection(path)
            row = conn.execute(
                "SELECT total_laps FROM race_sessions WHERE user_id = ? AND session_uid = ?",
                (user_id, uid),
            ).fetchone()
            self.assertEqual(row["total_laps"], 52)
            conn.close()

    def test_second_start_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user.sqlite"
            _seed(path)
            conn = open_connection(path)
            apply_schema(conn)
            user_id = conn.execute("SELECT id FROM users WHERE username = 'mathias'").fetchone()["id"]
            conn.close()
            rec = UserdbRecorder(
                db_path=path,
                user_id=user_id,
                username="mathias",
                player_every_n=1,
                opponent_every_n=1,
                queue_max=500,
                batch_ms=10,
                batch_rows=10,
            )
            with mock.patch("telemetry.userdb.hooks.register_recorder") as reg:
                rec.start()
                worker = rec._worker
                rec.start()
                self.assertEqual(reg.call_count, 1)
            self.assertIs(rec._worker, worker)
            self.assertTrue(worker.is_alive())
            rec.stop()


if __name__ == "__main__":
    unittest.main()