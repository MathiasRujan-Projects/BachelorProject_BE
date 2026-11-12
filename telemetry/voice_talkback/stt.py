"""Speech recognition. CPU tiny is preferred so F1 26 keeps the GPU.

An empty or low-confidence transcript is rejected. Audio bytes are not kept.
"""
from __future__ import annotations

import io
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
import wave
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger("telemetry.voice_talkback.stt")

RACING_PROMPT = (
    "Formula 1 team radio in English. Box, pit, undercut, overcut, tyres, fuel, "
    "gap, damage, position, safety car, DRS, strategy."
)


@dataclass
class Transcript:
    text: str
    confidence: float
    engine: str
    latency_s: float
    accepted: bool
    reason: str = ""


def pcm_to_wav(pcm: bytes, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return buf.getvalue()


def _join(fn, timeout: float):
    box: dict = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001 - returned to the caller
            box["error"] = exc

    thread = threading.Thread(target=target, name="talkback-stt", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError("speech recognition timed out")
    if "error" in box:
        raise box["error"]
    return box.get("value")


class SpeechRecognizer:
    def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> Transcript:
        raise NotImplementedError


class UnavailableRecognizer(SpeechRecognizer):
    def __init__(self, reason: str) -> None:
        self.reason = reason

    def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> Transcript:
        return Transcript("", 0.0, "unavailable", 0.0, False, self.reason)


class FasterWhisperRecognizer(SpeechRecognizer):
    def __init__(self, model: str, device: str, compute: str, min_confidence: float, language: str) -> None:
        self.model_name = model
        self.device = device if device in ("cpu", "cuda") else "cpu"
        self.compute = compute
        self.min_confidence = min_confidence
        self.language = language
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        if self._model is not None:
            return self._model
        from faster_whisper import WhisperModel

        try:
            self._model = WhisperModel(self.model_name, device=self.device, compute_type=self.compute)
        except Exception:
            if self.device != "cpu":
                logger.warning("speech model could not use %s; falling back to CPU", self.device)
                self.device = "cpu"
                self.compute = "int8"
                self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
            else:
                raise
        return self._model

    def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> Transcript:
        started = time.perf_counter()
        wav = pcm_to_wav(pcm, sample_rate)

        def run():
            with self._lock:
                model = self._load()
            import tempfile

            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
                handle.write(wav)
                path = handle.name
            try:
                segments, info = model.transcribe(
                    path,
                    language=self.language,
                    vad_filter=True,
                    initial_prompt=RACING_PROMPT,
                )
                rows = list(segments)
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
            return rows, info

        rows, info = _join(run, 30.0)
        text = " ".join(str(row.text or "").strip() for row in rows).strip()
        no_speech = float(getattr(info, "language_probability", 1.0) or 1.0)
        logprobs = [float(row.avg_logprob) for row in rows if getattr(row, "avg_logprob", None) is not None]
        if logprobs:
            import math

            confidence = sum(math.exp(max(-8.0, value)) for value in logprobs) / len(logprobs)
        else:
            confidence = 0.0
        speech_probs = [float(getattr(row, "no_speech_prob", 0.0) or 0.0) for row in rows]
        if speech_probs and max(speech_probs) > 0.6:
            confidence = min(confidence, 0.2)
        elapsed = time.perf_counter() - started
        if not text:
            return Transcript("", confidence, f"faster-whisper:{self.model_name}:{self.device}", elapsed, False, "empty")
        if confidence < self.min_confidence:
            logger.info("transcript rejected confidence=%.2f text=%s", confidence, text)
            return Transcript(text, confidence, f"faster-whisper:{self.model_name}:{self.device}", elapsed, False, "low_confidence")
        logger.info(
            "transcript engine=faster-whisper model=%s device=%s latency_s=%.3f confidence=%.2f text=%s",
            self.model_name,
            self.device,
            elapsed,
            confidence,
            text,
        )
        return Transcript(text, confidence, f"faster-whisper:{self.model_name}:{self.device}", elapsed, True, "")


class OpenAIRecognizer(SpeechRecognizer):
    def __init__(self, min_confidence: float, language: str, timeout_s: float) -> None:
        self.min_confidence = min_confidence
        self.language = language
        self.timeout_s = timeout_s

    def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> Transcript:
        from telemetry.radio_voice import api_key

        key = api_key()
        if not key:
            return Transcript("", 0.0, "openai", 0.0, False, "no_api_key")
        started = time.perf_counter()
        wav = pcm_to_wav(pcm, sample_rate)
        boundary = "----talkback" + uuid.uuid4().hex
        body = _multipart(
            boundary,
            {
                "model": "gpt-4o-mini-transcribe",
                "language": self.language,
                "prompt": RACING_PROMPT,
            },
            "file",
            "speech.wav",
            "audio/wav",
            wav,
        )

        def run():
            req = urllib.request.Request(
                "https://api.openai.com/v1/audio/transcriptions",
                data=body,
                headers={"Authorization": f"Bearer {key}", "Content-Type": f"multipart/form-data; boundary={boundary}"},
                method="POST",
            )
            from telemetry.tls import context as tls_context

            with urllib.request.urlopen(req, timeout=self.timeout_s, context=tls_context()) as resp:
                return json.loads(resp.read().decode("utf-8"))

        try:
            payload = _join(run, self.timeout_s + 1.0)
        except TimeoutError:
            return Transcript("", 0.0, "openai", time.perf_counter() - started, False, "timeout")
        except urllib.error.HTTPError:
            logger.warning("speech recognition request failed")
            return Transcript("", 0.0, "openai", time.perf_counter() - started, False, "http_error")
        except Exception:
            logger.warning("speech recognition request failed")
            return Transcript("", 0.0, "openai", time.perf_counter() - started, False, "request_failed")
        text = " ".join(str(payload.get("text") or "").split()) if isinstance(payload, dict) else ""
        elapsed = time.perf_counter() - started
        if not text:
            return Transcript("", 0.0, "openai:gpt-4o-mini-transcribe", elapsed, False, "empty")
        logger.info("transcript engine=openai latency_s=%.3f text=%s", elapsed, text)
        return Transcript(text, 1.0, "openai:gpt-4o-mini-transcribe", elapsed, True, "")


def _multipart(boundary: str, fields: dict[str, str], file_field: str, filename: str, mime: str, payload: bytes) -> bytes:
    lines = []
    for name, value in fields.items():
        lines.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
    lines.append(
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n"
        ).encode()
        + payload
        + b"\r\n"
    )
    lines.append(f"--{boundary}--\r\n".encode())
    return b"".join(lines)


def build_recognizer(stt: str, model: str, device: str, compute: str, min_confidence: float, language: str, timeout_s: float) -> SpeechRecognizer:
    choice = (stt or "auto").lower()
    if choice == "none":
        return UnavailableRecognizer("speech recognition is disabled")
    if choice in ("auto", "faster_whisper"):
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            faster_whisper = None
        if faster_whisper is not None:
            return FasterWhisperRecognizer(model or "tiny", device or "cpu", compute or "int8", min_confidence, language or "en")
        if choice == "faster_whisper":
            return UnavailableRecognizer("faster-whisper is not installed")
    if choice in ("auto", "openai"):
        from telemetry.radio_voice import api_key

        if api_key():
            return OpenAIRecognizer(min_confidence, language or "en", timeout_s)
        if choice == "openai":
            return UnavailableRecognizer("OPENAI_API_KEY is not set")
    return UnavailableRecognizer("no speech engine is available")
