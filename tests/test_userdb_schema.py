from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from telemetry.userdb.config import SCHEMA_VERSION
from telemetry.userdb.db import apply_schema, current_schema_version, index_names, open_connection


class UserdbSchemaTests(unittest.TestCase):
    def test_schema_applies_on_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user.sqlite"
            conn = open_connection(path)
            apply_schema(conn)
            self.assertEqual(current_schema_version(conn), SCHEMA_VERSION)
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            self.assertIn("users", tables)
            self.assertIn("race_sessions", tables)
            self.assertIn("player_udp_entries", tables)
            self.assertIn("opponent_udp_entries", tables)
            self.assertIn("radio_events", tables)
            indexes = index_names(conn)
            self.assertIn("idx_race_sessions_user_started", indexes)
            self.assertIn("idx_player_udp_session_time", indexes)
            conn.close()

    def test_wal_mode_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user.sqlite"
            conn = open_connection(path)
            apply_schema(conn)
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")
            conn.close()


if __name__ == "__main__":
    unittest.main()