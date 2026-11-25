from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from telemetry.userdb.db import apply_schema, get_user_by_username, open_connection
from telemetry.userdb.passwords import hash_password, verify_password


def test_seed_idempotent():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "user.sqlite"
        env = {**dict(__import__("os").environ), "F1_USERDB_PATH": str(path)}
        for _ in range(2):
            subprocess.run(
                [sys.executable, "scripts/seed_user_mathias.py", "--path", str(path)],
                cwd=Path(__file__).resolve().parents[1],
                env=env,
                check=True,
                capture_output=True,
            )
        conn = open_connection(path)
        apply_schema(conn)
        user = get_user_by_username(conn, "mathias")
        assert user is not None
        assert user["display_name"] == "Mathias"
        conn.close()


def test_password_hash_only():
    stored = hash_password("test-secret")
    assert "test-secret" not in stored
    assert verify_password("test-secret", stored)
    assert not verify_password("wrong", stored)