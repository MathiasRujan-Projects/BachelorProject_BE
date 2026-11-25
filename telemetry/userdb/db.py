from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from telemetry.userdb.config import SCHEMA_VERSION

logger = logging.getLogger("telemetry.userdb")

_SCHEMA_REL = Path("database") / "schema_f1_users_sqlite.sql"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def schema_sql_path() -> Path:
    from telemetry.lap_builder import find_backend_dir

    return find_backend_dir() / _SCHEMA_REL


def open_connection(path: Path, *, create: bool = True) -> sqlite3.Connection:
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def current_schema_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("SELECT version FROM schema_version WHERE id = 1").fetchone()
    except sqlite3.Error:
        return 0
    if row is None:
        return 0
    return int(row["version"])


def apply_schema(conn: sqlite3.Connection, *, force: bool = False) -> None:
    existing = current_schema_version(conn)
    if existing >= SCHEMA_VERSION and not force:
        return
    sql_path = schema_sql_path()
    ddl = sql_path.read_text(encoding="utf-8")
    conn.executescript(ddl)
    conn.execute(
        "INSERT INTO schema_version (id, version, applied_at) VALUES (1, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET version = excluded.version, applied_at = excluded.applied_at",
        (SCHEMA_VERSION, _utc_now()),
    )
    conn.commit()


def get_user_by_username(conn: sqlite3.Connection, username: str) -> Optional[dict[str, Any]]:
    row = conn.execute(
        "SELECT id, username, display_name, password_hash, is_active FROM users WHERE username = ? COLLATE NOCASE",
        (username,),
    ).fetchone()
    if row is None:
        return None
    return dict(row)


def index_names(conn: sqlite3.Connection) -> set[str]:
    names: set[str] = set()
    for row in conn.execute("PRAGMA index_list(race_sessions)").fetchall():
        names.add(str(row[1]))
    for table in ("player_udp_entries", "opponent_udp_entries", "session_cars", "radio_events"):
        for row in conn.execute(f"PRAGMA index_list({table})").fetchall():
            names.add(str(row[1]))
    return names