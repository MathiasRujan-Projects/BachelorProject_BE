"""Measure ElevenLabs TTS wrapped around :class:`~telemetry.voice_talkback.synth.RadioSynthesizer`.

Does not edit ``synth.py``. Records latency, character count, cache use, and
voice id (never the API key).
"""
from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

from telemetry.voice_talkback.synth import RadioSynthesizer, _cache_dir, _model

# USD per character — verify against ElevenLabs pricing before billing.
# Labelled "to verify"; not fetched at runtime.
_DEFAULT_ELEVENLABS_USD_PER_CHAR = 0.000_03
_ELEVENLABS_RATE_ENV = "F1_ENGINEER_V2_TTS_USD_PER_CHAR"


@dataclass
class TtsLogRecord:
    tts_ms: float
    tts_chars: int
    cache_hit: bool
    voice_id: Optional[str]
    fallback: Optional[str]
    est_cost_usd: float = 0.0
    model: str = ""

    def public(self) -> dict[str, Any]:
        """Fields safe to append to delivery logs (no secrets)."""
        return {
            "tts_ms": round(self.tts_ms, 2),
            "tts_chars": self.tts_chars,
            "tts_cache_hit": self.cache_hit,
            "voice_id": self.voice_id,
            "fallback": self.fallback,
            "tts_est_cost_usd": round(self.est_cost_usd, 8),
            "tts_model": self.model,
        }


@dataclass
class TtsLogConfig:
    usd_per_char: float = field(default_factory=lambda: _rate_per_char())


def _rate_per_char() -> float:
    raw = os.getenv(_ELEVENLABS_RATE_ENV)
    if raw:
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    return _DEFAULT_ELEVENLABS_USD_PER_CHAR


def estimate_elevenlabs_cost(char_count: int, *, rate: Optional[float] = None) -> float:
    """Estimated USD for ``char_count`` billed characters (label rate to verify)."""
    per = _rate_per_char() if rate is None else float(rate)
    return max(0, int(char_count)) * per


def _cache_path(voice: str, model: str, style: str, spoken: str) -> Path:
    digest = hashlib.sha256(f"{voice}|{model}|{style}|{spoken}".encode("utf-8")).hexdigest()
    return _cache_dir() / f"{digest}.wav"


class InstrumentedRadioSynthesizer:
    """Delegates to ``RadioSynthesizer._tts`` and fills :class:`TtsLogRecord`."""

    def __init__(self, synth: Optional[RadioSynthesizer] = None, config: Optional[TtsLogConfig] = None) -> None:
        self._synth = synth or RadioSynthesizer()
        self._config = config or TtsLogConfig()
        self.last_record: Optional[TtsLogRecord] = None

    def synthesize_tts(self, text: str, style: str = "calm") -> Optional[bytes]:
        from telemetry.radio_delivery import voice_decision

        spoken = " ".join(str(text or "").split())
        chars = len(spoken)
        decision = voice_decision()
        voice = str(decision.get("voice_id") or "") or None
        model = self._synth.model or _model()
        if not decision.get("allow_tts"):
            reason = str(decision.get("reason") or "voice_unavailable")
            self.last_record = TtsLogRecord(
                tts_ms=0.0,
                tts_chars=chars,
                cache_hit=False,
                voice_id=voice,
                fallback=reason,
                est_cost_usd=0.0,
                model=model,
            )
            return None
        cache_hit = False
        if voice and spoken:
            cache_hit = _cache_path(voice, model, style, spoken).is_file()
        started = time.perf_counter()
        wav = self._synth._tts(spoken, style)
        tts_ms = (time.perf_counter() - started) * 1000.0
        fallback = None
        if wav is None:
            fallback = "timeout" if tts_ms >= (self._synth.timeout_s * 1000.0 * 0.95) else "tts_failed"
        cost = estimate_elevenlabs_cost(chars, rate=self._config.usd_per_char) if wav else 0.0
        self.last_record = TtsLogRecord(
            tts_ms=tts_ms,
            tts_chars=chars,
            cache_hit=cache_hit,
            voice_id=voice,
            fallback=fallback,
            est_cost_usd=cost,
            model=model,
        )
        return wav


def log_record_safe(record: TtsLogRecord, extra: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Merge a public record with extra fields, dropping key-like names."""
    out = record.public()
    for key, value in (extra or {}).items():
        if key.lower() in {"api_key", "authorization", "xi-api-key", "key", "openai_api_key"}:
            continue
        out[key] = value
    return out