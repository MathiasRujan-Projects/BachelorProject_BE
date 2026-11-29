from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Optional

from telemetry.lap_builder import find_backend_dir

logger = logging.getLogger("telemetry.userdb.config")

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


def _read_build_info(root: Path) -> Optional[str]:
    path = root / "BUILD_INFO.txt"
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text[:120] if text else None


def _git_short_sha(root: Path) -> Optional[str]:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = (out.stdout or "").strip()
    return sha[:40] if sha and out.returncode == 0 else None


def resolve_build_tag() -> Optional[str]:
    """Build identity for UserDB rows: env, BUILD_INFO.txt, then git short SHA."""
    for key in ("F1_BUILD_TAG", "BUILD_TAG"):
        raw = (os.getenv(key) or "").strip()
        if raw:
            return raw[:120]
    root = find_backend_dir()
    from_file = _read_build_info(root)
    if from_file:
        return from_file
    sha = _git_short_sha(root)
    if sha:
        return sha
    return None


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
        "build_tag": resolve_build_tag(),
        "extra_json": store_full_extra_json(),
    }