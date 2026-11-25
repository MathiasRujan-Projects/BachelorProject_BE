from __future__ import annotations

import tempfile
from pathlib import Path

from telemetry.userdb.config import SCHEMA_VERSION
from telemetry.userdb.db import apply_schema, current_schema_version, index_names, open_connection


def test_schema_applies_on_temp_file():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "user.sqlite"
        conn = open_connection(path)
        apply_schema(conn)
        assert current_schema_version(conn) == SCHEMA_VERSION
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert "users" in tables
        assert "race_sessions" in tables
        assert "player_udp_entries" in tables
        assert "opponent_udp_entries" in tables
        assert "radio_events" in tables
        indexes = index_names(conn)
        assert "idx_race_sessions_user_started" in indexes
        assert "idx_player_udp_session_time" in indexes
        conn.close()