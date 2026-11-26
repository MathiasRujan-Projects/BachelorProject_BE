from __future__ import annotations

import os
from pathlib import Path

from telemetry.lap_builder import find_backend_dir

SCHEMA_VERSION = 1

DEFAULT_USERNAME = "mathias"
DEFAULT_PLAYER_HZ = 10
DEFAULT_OPPONENT_HZ = 4
DEFAULT_QUEUE_MAX = 8000
DEFAULT_BATCH_MS = 50.0
DEFAULT_BATCH_ROWS = 400
GAME_TICK_HZ = 60


def _env_bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def default_db_path() -> Path:
    return find_backend_dir() / "data" / "userdb" / "f1_users.sqlite"


def userdb_enabled() -> bool:
    return _env_bool("F1_USERDB_ENABLED", False)


def resolve_db_path() -> Path:
    raw = os.getenv("F1_USERDB_PATH", "").strip()
    if raw:
        return Path(raw).expanduser()
    return default_db_path()


def resolve_username() -> str:
    for key in ("F1_USERDB_USERNAME", "F1_USERDB_USER"):
        v = os.getenv(key, "").strip()
        if v:
            return v
    return DEFAULT_USERNAME


def sample_every_n(target_hz: int) -> int:
    """Frames kept per ``GAME_TICK_HZ`` tick rate; ``0`` target_hz keeps every frame."""
    if target_hz <= 0:
        return 1
    n = max(1, int(round(GAME_TICK_HZ / target_hz)))
    return n


def store_full_extra_json() -> bool:
    raw = (os.getenv("F1_USERDB_EXTRA_JSON") or "0").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def load_settings() -> dict:
    player_hz = int(os.getenv("F1_USERDB_PLAYER_HZ", str(DEFAULT_PLAYER_HZ)))
    opponent_hz = int(os.getenv("F1_USERDB_OPPONENT_HZ", str(DEFAULT_OPPONENT_HZ)))
    return {
        "enabled": userdb_enabled(),
        "path": resolve_db_path(),
        "username": resolve_username(),
        "player_every_n": sample_every_n(player_hz),
        "opponent_every_n": sample_every_n(opponent_hz),
        "queue_max": int(os.getenv("F1_USERDB_QUEUE_MAX", str(DEFAULT_QUEUE_MAX))),
        "batch_ms": float(os.getenv("F1_USERDB_BATCH_MS", str(DEFAULT_BATCH_MS))),
        "batch_rows": int(os.getenv("F1_USERDB_BATCH_ROWS", str(DEFAULT_BATCH_ROWS))),
        "build_tag": os.getenv("F1_BUILD_TAG") or os.getenv("BUILD_TAG"),
        "extra_json": store_full_extra_json(),
    }