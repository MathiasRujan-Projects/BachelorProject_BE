from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from telemetry.session_lifecycle import reset_lifecycle
from telemetry.userdb.db import apply_schema, open_connection
from telemetry.userdb.repo import list_session_cars, list_sessions_for_user, opponent_entries, player_entries
from telemetry.userdb.recorder import UserdbRecorder


def _seed(path: Path) -> None:
    subprocess.run(
        [sys.executable, "scripts/seed_user_mathias.py", "--path", str(path)],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
    )


def _synthetic_lap_packet(uid: str, frame: int, player: int = 0) -> dict:
    cars = []
    for idx in range(20):
        cars.append(
            {
                "index": idx,
                "position": idx + 1,
                "delta_to_leader_ms": idx * 100,
                "delta_to_car_in_front_ms": 100 if idx else 0,
                "current_lap_num": 2,
                "pit_status": 0,
                "lap_distance_m": 100.0,
                "total_distance_m": 1000.0 + idx,
                "result_status": 2 if idx < 19 else 1,
                "last_lap_time_ms": 90000,
                "num_pit_stops": 0,
                "driver_status": 0,
                "penalties": 0,
            }
        )
    return {
        "session_uid": uid,
        "player_car_index": player,
        "frame_identifier": frame,
        "session_time": frame / 60.0,
        "cars_progress": cars,
        "race_state": {
            "lap_number": 2,
            "lap_distance": 50.0,
            "position": 5,
            "sector": 1,
        },
        "driver_inputs": {"speed": 280, "throttle": 0.9, "brake": 0.0, "steer": 0.1, "gear": 7},
    }


def test_synthetic_session_persistence():
    reset_lifecycle()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "user.sqlite"
        _seed(path)
        conn = open_connection(path)
        apply_schema(conn)
        row = conn.execute("SELECT id FROM users WHERE username = 'mathias'").fetchone()
        user_id = row["id"]
        conn.close()

        rec = UserdbRecorder(
            db_path=path,
            user_id=user_id,
            username="mathias",
            player_every_n=3,
            opponent_every_n=12,
            queue_max=5000,
            batch_ms=20,
            batch_rows=50,
        )
        rec.start()
        uid = str(uuid.uuid4())
        rec._on_lifecycle_event(
            "session_confirmed",
            {
                "session_uid": uid,
                "track_id": 8,
                "track_name": "Monza",
                "session_type": 10,
                "player_car_idx": 0,
            },
        )
        for frame in range(180):
            rec.offer(_synthetic_lap_packet(uid, frame))
        rec.offer_radio({"text": "Push", "kind": "lap_radio", "lap_number": 2, "emitted_utc": "2026-01-01T00:00:00Z"}, session_uid=uid)
        rec.offer_strategy(
            {"text": "Box lap 12", "kind": "strategy", "lap_number": 2, "emitted_utc": "2026-01-01T00:00:01Z"},
            session_uid=uid,
        )
        rec._on_lifecycle_event("session_ended", {"session_uid": uid, "reason": "test"})
        rec.stop()

        conn = open_connection(path)
        sessions = list_sessions_for_user(conn, user_id)
        assert len(sessions) == 1
        sid = sessions[0]["id"]
        players = player_entries(conn, sid)
        opponents = opponent_entries(conn, sid, 5)
        assert players
        assert all(p["car_idx"] == 0 for p in players)
        assert opponents
        assert all(o["car_idx"] != 0 for o in opponents)
        assert len(players) <= 61
        assert len(opponents) <= 20 * 16
        cars = list_session_cars(conn, sid)
        radios = conn.execute("SELECT COUNT(*) FROM radio_events WHERE session_id = ?", (sid,)).fetchone()[0]
        strategies = conn.execute("SELECT COUNT(*) FROM strategy_events WHERE session_id = ?", (sid,)).fetchone()[0]
        assert radios >= 1
        assert strategies >= 1
        conn.close()


def test_queue_overflow_counter():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "user.sqlite"
        _seed(path)
        rec = UserdbRecorder(
            db_path=path,
            user_id="a7f3c2e1-5b4d-4e8f-9c0a-1b2d3e4f5a6b",
            username="mathias",
            player_every_n=1,
            opponent_every_n=1,
            queue_max=5,
            batch_ms=500,
            batch_rows=1000,
        )
        rec.start()
        before = rec.dropped
        for i in range(200):
            rec.offer({"session_uid": "x", "frame_identifier": i, "player_car_index": 0})
        time.sleep(0.05)
        assert rec.dropped > before
        rec.stop()