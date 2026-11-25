from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from telemetry.userdb.db import apply_schema, get_user_by_username, open_connection
from telemetry.userdb.passwords import hash_password, verify_password

BACKEND = Path(__file__).resolve().parents[1]


class UserdbSeedTests(unittest.TestCase):
    def test_seed_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user.sqlite"
            for _ in range(2):
                subprocess.run(
                    [sys.executable, "scripts/seed_user_mathias.py", "--path", str(path)],
                    cwd=BACKEND,
                    check=True,
                    capture_output=True,
                )
            conn = open_connection(path)
            apply_schema(conn)
            user = get_user_by_username(conn, "mathias")
            self.assertIsNotNone(user)
            self.assertEqual(user["display_name"], "Mathias")
            conn.close()

    def test_password_hash_only(self) -> None:
        stored = hash_password("test-secret")
        self.assertNotIn("test-secret", stored)
        self.assertTrue(verify_password("test-secret", stored))
        self.assertFalse(verify_password("wrong", stored))


if __name__ == "__main__":
    unittest.main()