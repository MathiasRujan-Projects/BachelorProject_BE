"""Conversational version selection.

The stored profile chooses v1 or v2. An environment variable overrides that
file for one process, the same way other talkback settings work. An unknown
value is v1. This module does not score a lap or open the database.

The talkback service reads the version once at the start of a driver turn and
passes that string into the dispatcher. The dispatcher does not read it again
for the same turn, so a profile edit cannot switch versions halfway through
an answer.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

from telemetry.lap_builder import find_backend_dir

ENV_NAME = "RACE_ENGINEER_CONVERSATION_VERSION"
VERSIONS = ("v1", "v2")


def normalize_version(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in VERSIONS:
        return text
    return "v1"


def preferences_file(backend: Optional[Path] = None) -> Path:
    root = backend or find_backend_dir()
    return root / "models" / "phase7" / "engineer_preferences.json"


def load_conversation_version(backend: Optional[Path] = None) -> str:
    """Version for the next turn. Read once by the caller and then kept."""
    override = os.getenv(ENV_NAME)
    if override is not None and str(override).strip() != "":
        return normalize_version(override)
    path = preferences_file(backend)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "v1"
    if not isinstance(data, dict):
        return "v1"
    block = data.get("race_engineer_conversation_version")
    if isinstance(block, str):
        return normalize_version(block)
    if isinstance(block, dict):
        return normalize_version(block.get("value"))
    return "v1"
