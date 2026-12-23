"""UserDB recording fixes: cross-process radio/strategy binding, tyres, finalization."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_USERDB_ENABLED", "0")

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.live_message_feed import publish_live_message  # noqa: E402
from telemetry.userdb.db import apply_schema, open_connection  # noqa: E402
from telemetry.userdb.strategy_record import record_strategy_brief_update  # noqa: E402
from telemetry.userdb.hooks import register_recorder  # noqa: E402
from telemetry.userdb.recorder import UserdbRecorder  # noqa: E402


def _seed(path: Path) -> str:
    subprocess.run(
        [sys.executable, "scripts/seed_user_mathias.py", "--path", str(path)],
        cwd=BACKEND,
        check=True,
        capture_output=True,
    )
    conn = open_connection(path)
    apply_schema(conn)
    user_id = conn.execute("SELECT id FROM users WHERE username = 'mathias'").fetchone()["id"]
    conn.close()
    return str(user_id)


class UserDbMontrealRecordingTests(unittest.TestCase):
    def test_engineer_radio_without_in_memory_binding(self) -> None:
        """Live engineer process: session row created in API process, radio in engineer process."""
        signed = "-3689927261155151138"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user.sqlite"
            user_id = _seed(path)

            api_rec = UserdbRecorder(
                db_path=path,
                user_id=user_id,
                username="mathias",
                player_every_n=1,
                opponent_every_n=1,
                queue_max=500,
                batch_ms=5,
                batch_rows=5,
            )
            api_rec.start()
            api_rec._on_lifecycle_event(
                "session_confirmed",
                {
                    "session_uid": signed,
                    "track_id": 6,
                    "track_name": "Montreal",
                    "session_type": 15,
                    "player_car_idx": 21,
                    "total_laps": 25,
                },
            )
            time.sleep(0.1)
            api_rec.stop()

            engineer_rec = UserdbRecorder(
                db_path=path,
                user_id=user_id,
                username="mathias",
                player_every_n=1,
                opponent_every_n=1,
                queue_max=500,
                batch_ms=5,
                batch_rows=5,
            )
            engineer_rec.start()
            register_recorder(engineer_rec)
            with tempfile.TemporaryDirectory() as feed_dir:
                feed_path = Path(feed_dir) / "feed.json"
                publish_live_message(
                    lap_number=5,
                    text="Pit window open. Box on lap 9.",
                    kind="lap_radio",
                    session_uid=signed,
                    path=feed_path,
                    source="automatic",
                )
                record_strategy_brief_update(
                    {
                        "updated_utc": "2026-11-29T12:00:00Z",
                        "session_uid": signed,
                        "lap": 5,
                        "live_lap": 6,
                        "strategy": {
                            "available": True,
                            "call": "STAY_OUT",
                            "target_lap": 8,
                            "recommended_tyre": "mediums",
                            "stops": [{"lap": 8, "compound": "C4", "compound_name": "mediums"}],
                        },
                    },
                    previous={},
                )
            time.sleep(0.25)
            engineer_rec.stop()
            register_recorder(None)

            conn = open_connection(path)
            sid = conn.execute("SELECT id FROM race_sessions WHERE session_uid = ?", (signed,)).fetchone()["id"]
            radios = conn.execute(
                "SELECT kind, text FROM radio_events WHERE session_id = ?", (sid,)
            ).fetchall()
            strategies = conn.execute(
                "SELECT COUNT(*) AS n FROM strategy_events WHERE session_id = ?", (sid,)
            ).fetchone()["n"]
            self.assertEqual(len(radios), 1)
            self.assertEqual(radios[0]["kind"], "lap_radio")
            self.assertGreaterEqual(strategies, 1)
            conn.close()

    def test_player_tyre_fields_and_lap_age_start(self) -> None:
        signed = "9001"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user.sqlite"
            user_id = _seed(path)
            rec = UserdbRecorder(
                db_path=path,
                user_id=user_id,
                username="mathias",
                player_every_n=1,
                opponent_every_n=99,
                queue_max=500,
                batch_ms=5,
                batch_rows=5,
                finalize_on_stop=True,
            )
            rec.start()
            rec._on_lifecycle_event(
                "session_confirmed",
                {
                    "session_uid": signed,
                    "track_id": 6,
                    "player_car_idx": 21,
                    "total_laps": 25,
                },
            )
            base = {
                "session_uid": signed,
                "player_car_index": 21,
                "frame_identifier": 1,
                "session_time": 10.0,
                "driver_inputs": {"speed": 280},
                "race_state": {"lap_number": 2, "position": 9, "pit_status": 0},
                "tyre_status": {
                    "tyre_compound_actual": 17,
                    "tyre_compound_visual": 17,
                    "tyre_age_laps": 1,
                },
                "tyre_wear_partial": {
                    "tyre_wear_fl": 0.12,
                    "tyre_wear_fr": 0.11,
                    "tyre_wear_rl": 0.1,
                    "tyre_wear_rr": 0.09,
                },
                "cars_compounds": [
                    {
                        "index": 21,
                        "tyre_compound_actual": 17,
                        "tyre_compound_visual": 17,
                        "tyres_age_laps": 1,
                    }
                ],
            }
            rec.offer({**base, "frame_identifier": 1, "session_time": 10.0})
            rec.offer(
                {
                    **base,
                    "frame_identifier": 2,
                    "session_time": 11.0,
                    "race_state": {"lap_number": 3, "position": 8, "pit_status": 0},
                    "tyre_status": {
                        "tyre_compound_actual": 17,
                        "tyre_compound_visual": 17,
                        "tyre_age_laps": 0,
                    },
                    "cars_compounds": [
                        {
                            "index": 21,
                            "tyre_compound_actual": 17,
                            "tyre_compound_visual": 17,
                            "tyres_age_laps": 0,
                        }
                    ],
                }
            )
            rec.offer(
                {
                    "session_uid": signed,
                    "player_car_index": 21,
                    "frame_identifier": 3,
                    "session_time": 12.0,
                    "cars_progress": [
                        {
                            "index": 21,
                            "position": 8,
                            "current_lap_num": 3,
                            "last_lap_time_ms": 74000,
                            "result_status": 2,
                            "pit_status": 0,
                        }
                    ],
                    "cars_compounds": [
                        {
                            "index": 21,
                            "tyre_compound_actual": 17,
                            "tyre_compound_visual": 17,
                            "tyres_age_laps": 1,
                        }
                    ],
                    "race_state": {"lap_number": 3, "position": 8},
                }
            )
            time.sleep(0.3)
            rec.stop()

            conn = open_connection(path)
            sid = conn.execute("SELECT id FROM race_sessions WHERE session_uid = ?", (signed,)).fetchone()["id"]
            row = conn.execute(
                """
                SELECT tyre_compound_actual, tyre_compound_visual, tyre_age_laps, tyre_wear_fl
                FROM player_udp_entries WHERE session_id = ?
                ORDER BY session_time DESC LIMIT 1
                """,
                (sid,),
            ).fetchone()
            self.assertEqual(row["tyre_compound_actual"], 17)
            self.assertEqual(row["tyre_compound_visual"], 17)
            self.assertIsNotNone(row["tyre_age_laps"])
            self.assertIsNotNone(row["tyre_wear_fl"])
            lap2 = conn.execute(
                """
                SELECT tyre_age_start FROM race_laps
                WHERE session_id = ? AND car_idx = 21 AND lap_number = 2
                """,
                (sid,),
            ).fetchone()
            self.assertIsNotNone(lap2)
            self.assertEqual(lap2["tyre_age_start"], 1)
            session = conn.execute(
                "SELECT ended_at, outcome, result_position FROM race_sessions WHERE id = ?",
                (sid,),
            ).fetchone()
            self.assertIsNotNone(session["ended_at"])
            self.assertEqual(session["outcome"], "ended")
            self.assertEqual(session["result_position"], 8)
            conn.close()

    def test_stop_finalizes_live_session_without_lifecycle_hook(self) -> None:
        signed = "9002"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user.sqlite"
            user_id = _seed(path)
            rec = UserdbRecorder(
                db_path=path,
                user_id=user_id,
                username="mathias",
                player_every_n=1,
                opponent_every_n=99,
                queue_max=500,
                batch_ms=5,
                batch_rows=5,
                finalize_on_stop=True,
            )
            rec.start()
            rec._on_lifecycle_event(
                "session_confirmed",
                {"session_uid": signed, "player_car_idx": 21, "total_laps": 25},
            )
            rec.offer(
                {
                    "session_uid": signed,
                    "player_car_index": 21,
                    "frame_identifier": 1,
                    "session_time": 1.0,
                    "driver_inputs": {"speed": 200},
                    "race_state": {"lap_number": 4, "position": 6, "result_status": 2},
                }
            )
            time.sleep(0.2)
            rec.stop()

            conn = open_connection(path)
            row = conn.execute(
                "SELECT ended_at, outcome, result_position FROM race_sessions WHERE session_uid = ?",
                (signed,),
            ).fetchone()
            self.assertIsNotNone(row["ended_at"])
            self.assertEqual(row["outcome"], "ended")
            self.assertEqual(row["result_position"], 6)
            conn.close()

    def test_stop_does_not_overwrite_official_finish(self) -> None:
        signed = "9003"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user.sqlite"
            user_id = _seed(path)
            rec = UserdbRecorder(
                db_path=path,
                user_id=user_id,
                username="mathias",
                player_every_n=1,
                opponent_every_n=99,
                queue_max=500,
                batch_ms=5,
                batch_rows=5,
                finalize_on_stop=True,
            )
            rec.start()
            rec._on_lifecycle_event(
                "session_confirmed",
                {"session_uid": signed, "player_car_idx": 21, "total_laps": 25},
            )
            rec.offer(
                {
                    "session_uid": signed,
                    "player_car_index": 21,
                    "frame_identifier": 1,
                    "session_time": 1.0,
                    "driver_inputs": {"speed": 200},
                    "race_state": {"lap_number": 24, "position": 1, "result_status": 3},
                }
            )
            time.sleep(0.2)
            rec.offer(
                {
                    "session_uid": signed,
                    "player_car_index": 21,
                    "frame_identifier": 2,
                    "session_time": 2.0,
                    "driver_inputs": {"speed": 200},
                    "race_state": {"lap_number": 24, "position": 9, "result_status": 2},
                    "final_classification": {
                        "cars": [{"index": 21, "position": 1, "num_laps": 24}],
                    },
                }
            )
            time.sleep(0.2)
            rec.stop()

            conn = open_connection(path)
            row = conn.execute(
                "SELECT ended_at, outcome, result_position FROM race_sessions WHERE session_uid = ?",
                (signed,),
            ).fetchone()
            self.assertIsNotNone(row["ended_at"])
            self.assertEqual(row["outcome"], "ended")
            self.assertEqual(row["result_position"], 1)
            conn.close()


if __name__ == "__main__":
    unittest.main()