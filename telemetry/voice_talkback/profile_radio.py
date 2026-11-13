"""Radio controls stored on the driver profile.

The voice service reads this block when `configured` is true. Until then, the
environment variables keep their existing meaning. Phase 5 is not involved.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger("telemetry.voice_talkback.profile_radio")

from telemetry.voice_talkback.config import KEY_NAMES, TalkbackConfig
from telemetry.voice_talkback.modes import MODES

TIMEOUT_MIN = 3.0
TIMEOUT_MAX = 60.0


def default_radio_ptt() -> dict[str, Any]:
    return {
        "configured": False,
        "mode": "hold",
        "wheel_api": "winmm",
        "wheel_index": None,
        "wheel_button": None,
        "wheel_name": "",
        "vendor_id": None,
        "product_id": None,
        "ptt_key": "RIGHT_CTRL",
        "feedback_open": True,
        "feedback_close": True,
        "record_timeout_s": 20.0,
        "status": "persisted",
        "detail": "Applied by the voice-talkback service. A BOX call is still Phase 5, not this setting.",
    }


def normalize_radio_ptt(payload: Any, current: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("radio_ptt must be an object")
    base = dict(current or default_radio_ptt())
    mode = payload.get("mode", base.get("mode"))
    if mode not in MODES:
        raise ValueError("radio mode must be hold or toggle")
    key = str(payload.get("ptt_key", base.get("ptt_key") or "RIGHT_CTRL")).strip().upper().replace(" ", "_")
    if key not in KEY_NAMES:
        raise ValueError("keyboard shortcut is not one of the supported keys")
    api = str(payload.get("wheel_api", base.get("wheel_api") or "winmm")).strip().lower()
    if api not in ("winmm", "xinput"):
        raise ValueError("wheel api must be winmm or xinput")
    button = _optional_int(payload.get("wheel_button", base.get("wheel_button")), "wheel button")
    if button is not None and not 1 <= button <= 32:
        raise ValueError("wheel button must be from 1 to 32")
    index = _optional_int(payload.get("wheel_index", base.get("wheel_index")), "wheel index")
    if index is not None and not 0 <= index <= 15:
        raise ValueError("wheel index must be from 0 to 15")
    timeout = payload.get("record_timeout_s", base.get("record_timeout_s"))
    try:
        timeout_s = float(timeout)
    except (TypeError, ValueError) as exc:
        raise ValueError("recording timeout must be a number of seconds") from exc
    if not TIMEOUT_MIN <= timeout_s <= TIMEOUT_MAX:
        raise ValueError(f"recording timeout must be between {int(TIMEOUT_MIN)} and {int(TIMEOUT_MAX)} seconds")
    vendor = _optional_int(payload.get("vendor_id", base.get("vendor_id")), "vendor id")
    product = _optional_int(payload.get("product_id", base.get("product_id")), "product id")
    name = str(payload.get("wheel_name", base.get("wheel_name") or ""))[:80]
    return {
        "configured": True,
        "mode": mode,
        "wheel_api": api,
        "wheel_index": index,
        "wheel_button": button,
        "wheel_name": name,
        "vendor_id": vendor,
        "product_id": product,
        "ptt_key": key,
        "feedback_open": _bool(payload.get("feedback_open", base.get("feedback_open", True))),
        "feedback_close": _bool(payload.get("feedback_close", base.get("feedback_close", True))),
        "record_timeout_s": timeout_s,
        "status": "persisted",
        "detail": default_radio_ptt()["detail"],
    }


def apply_profile(cfg: TalkbackConfig, prefs: Optional[dict[str, Any]] = None) -> bool:
    if prefs is None:
        from telemetry.driver_dna import load_preferences

        prefs = load_preferences()
    radio = prefs.get("radio_ptt") if isinstance(prefs, dict) else None
    if not isinstance(radio, dict) or not radio.get("configured"):
        return False
    try:
        radio = normalize_radio_ptt(radio, radio)
    except ValueError:
        logger.warning("saved radio settings were ignored because they are invalid")
        return False
    cfg.mode = radio["mode"]
    cfg.ptt_key = radio["ptt_key"]
    cfg.ptt_vk = KEY_NAMES[radio["ptt_key"]]
    cfg.wheel_api = radio["wheel_api"]
    cfg.wheel_index = radio["wheel_index"]
    cfg.wheel_button = radio["wheel_button"]
    cfg.wheel_name = radio["wheel_name"]
    cfg.vendor_id = radio["vendor_id"]
    cfg.product_id = radio["product_id"]
    cfg.feedback_open = bool(radio["feedback_open"])
    cfg.feedback_close = bool(radio["feedback_close"])
    cfg.record_timeout_s = float(radio["record_timeout_s"])
    return True


def _optional_int(value: Any, label: str) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a whole number") from exc


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")
