"""Talkback settings. Environment variables override the local config file.

The API key is never stored here and never logged.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from telemetry.lap_builder import find_backend_dir

KEY_NAMES = {
    "RIGHT_CTRL": 0xA3,
    "VK_RCONTROL": 0xA3,
    "LEFT_CTRL": 0xA2,
    "VK_LCONTROL": 0xA2,
    "RIGHT_ALT": 0xA5,
    "LEFT_ALT": 0xA4,
    "RIGHT_SHIFT": 0xA1,
    "LEFT_SHIFT": 0xA0,
    "SCROLL": 0x91,
    "SCROLL_LOCK": 0x91,
    "PAUSE": 0x13,
}

STYLE_FROM_RADIO = {"minimal": "concise", "balanced": "calm", "detailed": "firm"}
STYLES = ("calm", "concise", "firm")


def _backend() -> Path:
    return find_backend_dir()


def config_path() -> Path:
    return _backend() / "logs" / "voice_talkback" / "config.json"


def example_config_path() -> Path:
    return _backend() / "models" / "phase9" / "voice_talkback_v1" / "talkback_config.example.json"


def _bool(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


@dataclass
class TalkbackConfig:
    ptt_key: str = "RIGHT_CTRL"
    ptt_vk: int = 0xA3
    wheel_api: str = "winmm"
    wheel_index: Optional[int] = None
    wheel_button: Optional[int] = None
    wheel_name: str = ""
    mic_device: Optional[str] = None
    sample_rate: int = 16000
    max_record_s: float = 8.0
    min_record_s: float = 0.25
    silence_rms: float = 250.0
    poll_s: float = 0.01
    stt: str = "auto"
    stt_model: str = "tiny"
    stt_device: str = "cpu"
    stt_compute: str = "int8"
    stt_min_confidence: float = 0.35
    stt_timeout_s: float = 12.0
    language: str = "en"
    style: str = ""
    decision_stale_s: float = 180.0
    telemetry_url: str = "http://127.0.0.1:8000/telemetry"
    telemetry_timeout_s: float = 0.4
    shadow_root: str = ""
    queue_max: int = 2
    tts_timeout_s: float = 6.0
    tts_model: str = ""
    mode: str = "hold"
    feedback_open: bool = True
    feedback_close: bool = True
    record_timeout_s: float = 20.0
    debounce_s: float = 0.18
    vendor_id: Optional[int] = None
    product_id: Optional[int] = None
    play_critical: bool = False
    keep_audio: bool = False

    def resolved_style(self) -> str:
        if self.style in STYLES:
            return self.style
        return style_from_preferences()


def style_from_preferences(backend: Optional[Path] = None) -> str:
    path = (backend or _backend()) / "models" / "phase7" / "engineer_preferences.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "calm"
    radio = data.get("radio_style") if isinstance(data, dict) else None
    value = radio.get("value") if isinstance(radio, dict) else None
    return STYLE_FROM_RADIO.get(str(value), "calm")


def _from_mapping(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in TalkbackConfig.__dataclass_fields__:
        if key in raw and raw[key] not in ("", None):
            out[key] = raw[key]
    return out


def load_config(path: Optional[Path] = None) -> TalkbackConfig:
    file_raw: dict[str, Any] = {}
    target = path or config_path()
    if target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                file_raw = loaded
        except (OSError, json.JSONDecodeError):
            file_raw = {}
    env = {
        "ptt_key": os.getenv("TALKBACK_PTT_KEY"),
        "wheel_api": os.getenv("TALKBACK_WHEEL_API"),
        "wheel_index": os.getenv("TALKBACK_WHEEL_INDEX"),
        "wheel_button": os.getenv("TALKBACK_WHEEL_BUTTON"),
        "wheel_name": os.getenv("TALKBACK_WHEEL_NAME"),
        "mic_device": os.getenv("TALKBACK_MIC_DEVICE"),
        "sample_rate": os.getenv("TALKBACK_SAMPLE_RATE"),
        "max_record_s": os.getenv("TALKBACK_MAX_RECORD_S"),
        "silence_rms": os.getenv("TALKBACK_SILENCE_RMS"),
        "poll_s": os.getenv("TALKBACK_POLL_S"),
        "stt": os.getenv("TALKBACK_STT"),
        "stt_model": os.getenv("TALKBACK_STT_MODEL"),
        "stt_device": os.getenv("TALKBACK_STT_DEVICE"),
        "stt_compute": os.getenv("TALKBACK_STT_COMPUTE"),
        "stt_min_confidence": os.getenv("TALKBACK_STT_MIN_CONFIDENCE"),
        "stt_timeout_s": os.getenv("TALKBACK_STT_TIMEOUT_S"),
        "language": os.getenv("TALKBACK_LANGUAGE"),
        "style": os.getenv("TALKBACK_STYLE"),
        "decision_stale_s": os.getenv("TALKBACK_DECISION_STALE_S"),
        "telemetry_url": os.getenv("TALKBACK_TELEMETRY_URL"),
        "shadow_root": os.getenv("TALKBACK_SHADOW_ROOT"),
        "queue_max": os.getenv("TALKBACK_QUEUE_MAX"),
        "tts_timeout_s": os.getenv("TALKBACK_TTS_TIMEOUT_S"),
        "tts_model": os.getenv("TALKBACK_TTS_MODEL"),
        "play_critical": os.getenv("TALKBACK_PLAY_CRITICAL"),
        "keep_audio": os.getenv("TALKBACK_KEEP_AUDIO"),
        "mode": os.getenv("TALKBACK_PTT_MODE"),
        "feedback_open": os.getenv("TALKBACK_FEEDBACK_OPEN"),
        "feedback_close": os.getenv("TALKBACK_FEEDBACK_CLOSE"),
        "record_timeout_s": os.getenv("TALKBACK_RECORD_TIMEOUT_S"),
        "vendor_id": os.getenv("TALKBACK_WHEEL_VENDOR"),
        "product_id": os.getenv("TALKBACK_WHEEL_PRODUCT"),
    }
    merged = _from_mapping(file_raw)
    merged.update(_from_mapping({k: v for k, v in env.items() if v not in (None, "")}))
    cfg = TalkbackConfig()
    key_name = str(merged.get("ptt_key") or cfg.ptt_key).strip().upper().replace(" ", "_")
    cfg.ptt_key = key_name
    cfg.ptt_vk = KEY_NAMES.get(key_name, _int(key_name) or cfg.ptt_vk)
    if merged.get("wheel_api"):
        cfg.wheel_api = str(merged["wheel_api"]).strip().lower()
    cfg.wheel_index = _int(merged.get("wheel_index"))
    cfg.wheel_button = _int(merged.get("wheel_button"))
    if cfg.wheel_button is not None and cfg.wheel_button < 1:
        cfg.wheel_button = None
    cfg.wheel_name = str(merged.get("wheel_name") or "")
    mic = merged.get("mic_device")
    cfg.mic_device = None if mic in (None, "") else str(mic)
    cfg.sample_rate = _int(merged.get("sample_rate")) or cfg.sample_rate
    cfg.max_record_s = _float(merged.get("max_record_s"), cfg.max_record_s)
    cfg.silence_rms = _float(merged.get("silence_rms"), cfg.silence_rms)
    cfg.poll_s = _float(merged.get("poll_s"), cfg.poll_s)
    cfg.stt = str(merged.get("stt") or cfg.stt).strip().lower()
    cfg.stt_model = str(merged.get("stt_model") or cfg.stt_model)
    device = str(merged.get("stt_device") or cfg.stt_device).strip().lower()
    cfg.stt_device = device if device in ("cpu", "cuda") else "cpu"
    cfg.stt_compute = str(merged.get("stt_compute") or cfg.stt_compute)
    cfg.stt_min_confidence = _float(merged.get("stt_min_confidence"), cfg.stt_min_confidence)
    cfg.stt_timeout_s = _float(merged.get("stt_timeout_s"), cfg.stt_timeout_s)
    cfg.language = str(merged.get("language") or cfg.language)
    style = str(merged.get("style") or "").strip().lower()
    cfg.style = style if style in STYLES else ""
    cfg.decision_stale_s = _float(merged.get("decision_stale_s"), cfg.decision_stale_s)
    if merged.get("telemetry_url"):
        cfg.telemetry_url = str(merged["telemetry_url"])
    cfg.shadow_root = str(merged.get("shadow_root") or "")
    cfg.queue_max = max(1, _int(merged.get("queue_max")) or cfg.queue_max)
    cfg.tts_timeout_s = _float(merged.get("tts_timeout_s"), cfg.tts_timeout_s)
    cfg.tts_model = str(merged.get("tts_model") or "")
    if "play_critical" in merged:
        cfg.play_critical = _bool(merged.get("play_critical"), False)
    if "keep_audio" in merged:
        cfg.keep_audio = _bool(merged.get("keep_audio"), False)
    mode = str(merged.get("mode") or cfg.mode).strip().lower()
    cfg.mode = mode if mode in ("hold", "toggle") else "hold"
    if "feedback_open" in merged:
        cfg.feedback_open = _bool(merged.get("feedback_open"), True)
    if "feedback_close" in merged:
        cfg.feedback_close = _bool(merged.get("feedback_close"), True)
    cfg.record_timeout_s = min(60.0, max(3.0, _float(merged.get("record_timeout_s"), cfg.record_timeout_s)))
    cfg.vendor_id = _int(merged.get("vendor_id"))
    cfg.product_id = _int(merged.get("product_id"))
    return cfg
