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


def _tts_url(voice: str, latency: Optional[int]) -> str:
    """PCM request. Talkback adds ElevenLabs latency optimization on the same voice."""
    query = "output_format=pcm_16000"
    if latency is not None:
        level = max(0, min(4, int(latency)))
        query += f"&optimize_streaming_latency={level}"
    return f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?{query}"


class RadioSynthesizer:
    def __init__(self, timeout_s: float = 6.0, model: str = "", optimize_streaming_latency: Optional[int] = None) -> None:
        self.timeout_s = timeout_s
        self.model = model
        self.optimize_streaming_latency = optimize_streaming_latency

    def synthesize(self, result: Answer, style: str) -> Optional[bytes]:
        plan = getattr(result, "clip_plan", None)
        if plan:
            wav = self._clips(plan)
            if wav:
                return wav
            from telemetry.radio_delivery import authoritative_plan, clip_signature, log_delivery

            # A box / race-control / damage line stays the recorded clip.
            # A missing file is silence plus a log, not another voice.
            if authoritative_plan(plan):
                logger.warning("authoritative radio clip unavailable; not using another voice")
                log_delivery("failed", clip_signature(plan) or "clips", reason="authoritative_clip_unavailable")
                return None
        return self._tts(getattr(result, "text", ""), style)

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
        from telemetry.radio_delivery import log_delivery, voice_decision

        decision = voice_decision()
        ident = hashlib.sha256(spoken.encode("utf-8")).hexdigest()[:16]
        if not decision.get("allow_tts"):
            # The engineer voice is the configured ElevenLabs id. A different
            # voice, including the operating-system voice, is not used.
            logger.info(
                "dynamic radio skipped (%s); refusing a different voice",
                decision.get("reason"),
            )
            log_delivery("failed", ident, reason=str(decision.get("reason") or "voice_unavailable"))
            return None
        key = _api_key()
        voice = str(decision.get("voice_id") or "")
        if not key or not voice:
            log_delivery("failed", ident, reason="voice_unconfigured")
            return None
        model = self.model or _model()
        from telemetry.spoken_text import prepare_for_tts

        spoken = prepare_for_tts(spoken)
        if not spoken:
            return None
        tag = _TAGS.get(style, "[calm]")
        digest = hashlib.sha256(f"{voice}|{model}|{style}|{spoken}".encode("utf-8")).hexdigest()
        cached = _cache_dir() / f"{digest}.wav"
        if cached.is_file():
            try:
                return cached.read_bytes()
            except OSError:
                pass
        payload_text = f"{tag} {spoken}"
        body = json.dumps({"text": payload_text, "model_id": model}).encode("utf-8")
        # eleven_v3/v4 reject optimize_streaming_latency (HTTP 400 unsupported_model).
        latency = (
            None
            if str(model).startswith(("eleven_v3", "eleven_v4"))
            else self.optimize_streaming_latency
        )
        url = _tts_url(voice, latency)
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
