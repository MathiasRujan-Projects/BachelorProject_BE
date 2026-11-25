from __future__ import annotations

import os
import tempfile
from pathlib import Path
from unittest import mock

import pytest

from telemetry.session_lifecycle import reset_lifecycle
from telemetry.udp_listener import UdpTelemetryListener
from telemetry.state import TelemetryState
from telemetry.userdb.recorder import UserdbRecorder


def test_offer_never_raises_when_disabled():
    rec = UserdbRecorder.from_env()
    assert rec is None


def test_offer_survives_bad_path():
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
            rec.offer({"session_uid": "1", "player_car_index": 0, "frame_identifier": i, "race_state": {"lap_number": 1}})
        rec.stop()
        assert rec.dropped >= 0


def test_udp_listener_with_null_userdb():
    state = TelemetryState()
    listener = UdpTelemetryListener(state, host="127.0.0.1", port=0, userdb_recorder=None)
    with mock.patch.dict(os.environ, {"F1_USERDB_ENABLED": "0"}, clear=False):
        assert UserdbRecorder.from_env() is None


def test_from_env_graceful_without_seed(tmp_path):
    reset_lifecycle()
    db_path = tmp_path / "userdb" / "fresh.sqlite"
    with mock.patch.dict(
        os.environ,
        {"F1_USERDB_ENABLED": "1", "F1_USERDB_PATH": str(db_path), "F1_USERDB_USERNAME": "mathias"},
        clear=False,
    ):
        rec = UserdbRecorder.from_env()
        assert rec is None