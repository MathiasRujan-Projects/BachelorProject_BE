"""Wrap dynamic talkback TTS in the same radio open/close effects as recorded lines.

Recorded engineer lines (``talkback_ack``, lap radio, BOX clips) are rendered through
``RadioEngine`` with ``OPENING.mp3`` and ``CLOSING.mp3``. Dynamic talkback answers from
``POST /api/radio/speak`` must use the same framing so the final reply sounds like the
holding ack and other engineer calls.
"""
from __future__ import annotations

import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Optional

logger = logging.getLogger("telemetry.engineer_v2.radio_frame")

_EFFECT_DIR = "RADIOEFFECT"
_OPENING = "OPENING.mp3"
_CLOSING = "CLOSING.mp3"


def talkback_radio_cues_enabled() -> bool:
    raw = (os.getenv("F1_TALKBACK_RADIO_CUES") or "1").strip().lower()
    if raw in {"0", "false", "no", "off"}:
        return False
    return True


def _clips_root() -> Path:
    from telemetry.radio_clips import clips_root

    return clips_root()


def _ensure_radio_assembly(root: Path):
    if not (root / "radio_assembly").is_dir():
        raise FileNotFoundError(f"{root} has no radio_assembly folder")
    path = str(root)
    if path not in sys.path:
        sys.path.insert(0, path)
    from radio_assembly import audio  # noqa: WPS433
    from radio_assembly.assembler import AssemblyConfig, SentenceAudio, assemble_transmission  # noqa: WPS433

    return audio, AssemblyConfig, SentenceAudio, assemble_transmission


def _decode_wav_bytes(wav: bytes, audio_mod):
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
        path = Path(handle.name)
    try:
        path.write_bytes(wav)
        ready = audio_mod._read_wav(path)
        if ready is not None and len(ready):
            return ready
        return audio_mod.decode(path)
    finally:
        path.unlink(missing_ok=True)


def _samples_to_wav(samples, _audio_mod) -> bytes:
    from telemetry.radio_clips import _wav_bytes

    return _wav_bytes(samples)


def frame_talkback_wav(wav: Optional[bytes]) -> Optional[bytes]:
    """Return ``wav`` wrapped in radio open/close effects, or unchanged when framing is off."""
    if not wav:
        return wav
    if not talkback_radio_cues_enabled():
        return wav
    root = _clips_root()
    opening = root / "audio" / _EFFECT_DIR / _OPENING
    closing = root / "audio" / _EFFECT_DIR / _CLOSING
    if not opening.is_file() or not closing.is_file():
        logger.info("talkback radio cues skipped: effect files missing under %s", root)
        return wav
    try:
        audio_mod, AssemblyConfig, SentenceAudio, assemble_transmission = _ensure_radio_assembly(root)
        speech = _decode_wav_bytes(wav, audio_mod)
        config = AssemblyConfig()
        opening_s = audio_mod.decode(opening)
        closing_s = audio_mod.decode(closing)
        sentence = SentenceAudio(samples=speech, clips=[], joins=[])
        rendered = assemble_transmission([sentence], opening_s, closing_s, config)
        return _samples_to_wav(rendered.samples, audio_mod)
    except Exception:
        logger.warning("talkback radio framing failed; returning unframed audio", exc_info=True)
        return wav