"""One append-only line per conversational turn.

Microphone audio is not written here. A logging failure does not raise.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Optional

from telemetry.lap_builder import find_backend_dir

_LOCK = threading.Lock()


def events_path() -> Path:
    return find_backend_dir() / "logs" / "voice_talkback" / "events.jsonl"


def append_turn(payload: dict[str, Any], path: Optional[Path] = None) -> None:
    target = path or events_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(payload, ensure_ascii=True) + "\n"
        with _LOCK:
            with target.open("a", encoding="utf-8") as handle:
                handle.write(line)
    except OSError:
        return
