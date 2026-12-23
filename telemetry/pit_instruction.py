"""Wording for a BOX call that Phase 5 has already made.

This does not decide to pit. A visual tyre name is used only when the
operational strategy already published one. The MFD selection itself is not
in the UDP stream, so the line asks the driver to check it.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

VISUAL_NAMES = {
    "softs": "Softs",
    "mediums": "Mediums",
    "hards": "Hards",
    "inters": "Intermediates",
    "wets": "Full wets",
}


def visual_tyre_name(strategy: Optional[Mapping[str, Any]]) -> Optional[str]:
    if not isinstance(strategy, Mapping):
        return None
    raw = str(strategy.get("recommended_tyre") or "").strip().lower()
    return VISUAL_NAMES.get(raw)


def box_reminder(strategy: Optional[Mapping[str, Any]], *, urgent: bool = False) -> str:
    """Short suffix. The word Box stays in the call that this is attached to."""
    wing = ""
    if isinstance(strategy, Mapping) and strategy.get("repair_front_wing"):
        wing = " Change the front wing."
    name = visual_tyre_name(strategy)
    if name:
        return f"{name}.{wing} Check the MFD and confirm the stop."
    if urgent:
        return "Check tyre selection on the MFD and confirm the stop."
    return "Check tyre selection on the MFD and confirm the stop."


def is_box_call(radio: Optional[Mapping[str, Any]]) -> bool:
    if not isinstance(radio, Mapping):
        return False
    action = str(radio.get("action") or "").upper()
    code = str(radio.get("radio_code") or "")
    line = str(radio.get("radio_line") or "")
    return action == "BOX" or code == "box" or code.startswith("repair:") or line.startswith("Box")


def append_box_reminder(spoken: str, radio: Optional[Mapping[str, Any]]) -> str:
    text = " ".join(str(spoken or "").split())
    if not text or not is_box_call(radio):
        return text
    strategy = radio.get("strategy") if isinstance(radio, Mapping) else None
    extra = box_reminder(strategy if isinstance(strategy, Mapping) else None, urgent=True)
    if extra.lower() in text.lower():
        return text
    return f"{text} {extra}"
