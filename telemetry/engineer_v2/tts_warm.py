"""Background TTS cache warm-up for talkback answers (Build 2.3 Bahrain latency)."""
from __future__ import annotations

import hashlib
import logging
import os
import threading
from typing import Optional

logger = logging.getLogger("telemetry.engineer_v2.tts_warm")

_WARM_LOCK = threading.Lock()
_IN_FLIGHT: dict[str, threading.Thread] = {}
_RECENT: dict[str, float] = {}
_RECENT_MAX = 48


def _enabled() -> bool:
    raw = (os.getenv("F1_TALKBACK_TTS_WARM") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _key(text: str) -> str:
    spoken = " ".join(str(text or "").split())
    return hashlib.sha256(spoken.encode("utf-8")).hexdigest()


def warm_talkback_tts(text: str) -> None:
    """Populate the on-disk ElevenLabs cache while the holding ack may still be playing."""
    if not _enabled():
        return
    spoken = " ".join(str(text or "").split())
    if not spoken:
        return
    digest = _key(spoken)
    with _WARM_LOCK:
        if digest in _IN_FLIGHT:
            return
        _RECENT[digest] = 0.0
        if len(_RECENT) > _RECENT_MAX:
            oldest = next(iter(_RECENT))
            _RECENT.pop(oldest, None)

        def work() -> None:
            try:
                from telemetry.engineer_v2.voice_orchestrator import render_dynamic, talkback_synth_cap_s

                cap = talkback_synth_cap_s()
                render_dynamic(spoken, "calm", cap, talkback=True)
            except Exception:
                logger.debug("talkback tts warm-up failed", exc_info=True)
            finally:
                with _WARM_LOCK:
                    _IN_FLIGHT.pop(digest, None)

        thread = threading.Thread(target=work, name="talkback-tts-warm", daemon=True)
        _IN_FLIGHT[digest] = thread
        thread.start()


def default_answer_synth(text: str) -> None:
    warm_talkback_tts(text)


__all__ = ["default_answer_synth", "warm_talkback_tts"]