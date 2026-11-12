"""Speak a talkback line through the existing radio library, then ElevenLabs.

Recorded clips are used when the answer is one of their templates. Dynamic
speech uses the configured ElevenLabs voice. The API key is not logged.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

from telemetry.voice_talkback.query import Answer

logger = logging.getLogger("telemetry.voice_talkback.synth")

_TAGS = {"calm": "[calm]", "concise": "[focused]", "firm": "[firm]"}


def _cache_dir() -> Path:
    from telemetry.lap_builder import find_backend_dir

    path = find_backend_dir() / "logs" / "voice_talkback" / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _voice_id() -> str:
    return (os.getenv("ELEVENLABS_VOICE_ID") or "").strip()


def _api_key() -> str:
    return (os.getenv("ELEVENLABS_API_KEY") or "").strip()


def _model() -> str:
    return (os.getenv("TALKBACK_TTS_MODEL") or os.getenv("ELEVENLABS_MODEL_ID") or "eleven_v4").strip()


class RadioSynthesizer:
    def __init__(self, timeout_s: float = 6.0, model: str = "") -> None:
        self.timeout_s = timeout_s
        self.model = model

    def synthesize(self, result: Answer, style: str) -> Optional[bytes]:
        if result.clip_plan:
            wav = self._clips(result.clip_plan)
            if wav:
                return wav
        return self._tts(result.text, style)

    def _clips(self, plan: list) -> Optional[bytes]:
        try:
            from telemetry.radio_clips import render_wav
        except Exception:
            logger.warning("recorded radio library is not available")
            return None
        try:
            return render_wav(plan)
        except Exception:
            logger.warning("recorded radio line could not be rendered")
            return None

    def _tts(self, text: str, style: str) -> Optional[bytes]:
        spoken = " ".join(str(text or "").split())
        if not spoken:
            return None
        key = _api_key()
        voice = _voice_id()
        if not key or not voice:
            logger.info("dynamic radio skipped; ElevenLabs voice is not configured")
            return None
        model = self.model or _model()
        tag = _TAGS.get(style, "[calm]")
        payload_text = f"{tag} {spoken}"
        digest = hashlib.sha256(f"{voice}|{model}|{style}|{spoken}".encode("utf-8")).hexdigest()
        cached = _cache_dir() / f"{digest}.wav"
        if cached.is_file():
            try:
                return cached.read_bytes()
            except OSError:
                pass
        body = json.dumps({"text": payload_text, "model_id": model}).encode("utf-8")
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=pcm_16000"
        req = urllib.request.Request(
            url,
            data=body,
            headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/pcm"},
            method="POST",
        )
        try:
            from telemetry.tls import context as tls_context

            with urllib.request.urlopen(req, timeout=self.timeout_s, context=tls_context()) as resp:
                pcm = resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                logger.warning("ElevenLabs rate limit; talkback audio skipped")
            else:
                logger.warning("ElevenLabs speech request failed (%s)", exc.code)
            return None
        except (urllib.error.URLError, TimeoutError, OSError):
            logger.warning("ElevenLabs speech request timed out")
            return None
        if not pcm:
            return None
        from telemetry.voice_talkback.stt import pcm_to_wav

        wav = pcm_to_wav(pcm, 16000)
        try:
            cached.write_bytes(wav)
            self._trim_cache(cached.parent)
        except OSError:
            pass
        return wav

    @staticmethod
    def _trim_cache(folder: Path, keep: int = 200) -> None:
        files = sorted(folder.glob("*.wav"), key=lambda path: path.stat().st_mtime, reverse=True)
        for stale in files[keep:]:
            try:
                stale.unlink()
            except OSError:
                pass
