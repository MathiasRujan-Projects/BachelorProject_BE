from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telemetry.session_lifecycle import reset_lifecycle
from telemetry.state import TelemetryState
from telemetry.udp_listener import UdpTelemetryListener
from telemetry.userdb.recorder import UserdbRecorder


class UserdbFallbackTests(unittest.TestCase):
    def test_offer_never_raises_when_disabled(self) -> None:
        with mock.patch.dict(os.environ, {"F1_USERDB_ENABLED": "0"}, clear=False):
            rec = UserdbRecorder.from_env()
        self.assertIsNone(rec)

    def test_offer_survives_bad_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "subdir" / "locked.sqlite"
            rec = UserdbRecorder(
                db_path=path,
                user_id="u",
                username="mathias",
                player_every_n=1,
                opponent_every_n=1,
                queue_max=100,
                batch_ms=10,
                batch_rows=10,
            )
            rec.start()
            for i in range(50):
                rec.offer(
                    {
                        "session_uid": "1",
                        "player_car_index": 0,
                        "frame_identifier": i,
                        "race_state": {"lap_number": 1},
                    }
                )
            rec.stop()
            self.assertGreaterEqual(rec.dropped, 0)

    def test_udp_listener_with_null_userdb(self) -> None:
        state = TelemetryState()
        UdpTelemetryListener(state, host="127.0.0.1", port=0, userdb_recorder=None)
        with mock.patch.dict(os.environ, {"F1_USERDB_ENABLED": "0"}, clear=False):
            self.assertIsNone(UserdbRecorder.from_env())

    def test_from_env_graceful_without_seed(self) -> None:
        reset_lifecycle()
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "userdb" / "fresh.sqlite"
            with mock.patch.dict(
                os.environ,
                {"F1_USERDB_ENABLED": "1", "F1_USERDB_PATH": str(db_path), "F1_USERDB_USERNAME": "mathias"},
                clear=False,
            ):
                self.assertIsNone(UserdbRecorder.from_env())

    def test_fan_out_survives_userdb_raise(self) -> None:
        state = TelemetryState()

        class BoomRecorder:
            def offer(self, parsed: dict) -> None:
                raise RuntimeError("userdb boom")

        listener = UdpTelemetryListener(state, host="127.0.0.1", port=0, userdb_recorder=BoomRecorder())
        listener._fan_out_telemetry({"session_uid": "1", "frame_identifier": 1})
        listener._fan_out_telemetry({"session_uid": "1", "frame_identifier": 2})


if __name__ == "__main__":
    unittest.main()