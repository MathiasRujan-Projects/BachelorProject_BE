"""Session-boundary hooks for radio playback state (no talkback imports in live engineer)."""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def on_session_uid_changed(session_uid: Any) -> None:
    try:
        from telemetry.voice_talkback.audio_bus import reset_playback_claims

        reset_playback_claims(session_uid=session_uid)
    except Exception:
        logger.debug("playback claims reset skipped", exc_info=True)


__all__ = ["on_session_uid_changed"]