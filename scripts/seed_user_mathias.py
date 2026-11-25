#!/usr/bin/env python3
"""Idempotent seed for the phase-1 sole user (mathias). Password stays hashed only in the DB."""
from __future__ import annotations

import argparse
import secrets
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telemetry.userdb.config import resolve_db_path, resolve_username
from telemetry.userdb.db import apply_schema, get_user_by_username, open_connection
from telemetry.userdb.passwords import hash_password


MATHIAS_ID = "a7f3c2e1-5b4d-4e8f-9c0a-1b2d3e4f5a6b"


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed the default user into the SQLite user DB.")
    parser.add_argument("--path", type=Path, default=None, help="Override F1_USERDB_PATH")
    parser.add_argument("--username", default=None, help="Override F1_USERDB_USERNAME")
    parser.add_argument(
        "--set-password",
        action="store_true",
        help="Generate a one-time password at seed time (printed once to stdout, never stored in repo).",
    )
    args = parser.parse_args()
    path = args.path or resolve_db_path()
    username = (args.username or resolve_username()).lower()
    conn = open_connection(path)
    apply_schema(conn)
    existing = get_user_by_username(conn, username)
    password_hash = None
    one_time: str | None = None
    if args.set_password:
        one_time = secrets.token_urlsafe(16)
        password_hash = hash_password(one_time)
    if existing is None:
        conn.execute(
            """
            INSERT INTO users (id, username, display_name, password_hash, is_active)
            VALUES (?, ?, ?, ?, 1)
            """,
            (MATHIAS_ID if username == "mathias" else str(uuid.uuid4()), username, "Mathias", password_hash),
        )
        conn.commit()
        print(f"Created user {username!r} at {path}")
    else:
        if password_hash is not None:
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, existing["id"]))
            conn.commit()
            print(f"Updated password hash for {username!r}")
        else:
            print(f"User {username!r} already present (id={existing['id']})")
    conn.close()
    if one_time:
        print("One-time password (store offline; not saved in repo):", one_time)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())