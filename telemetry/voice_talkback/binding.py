"""One steering-wheel button registration at a time.

Buttons that are already down when registration starts do not count. The next
down edge on a button that was up does. Push-to-talk stays idle while this
session is listening or waiting for confirmation.
"""
from __future__ import annotations

import time
from typing import Any, Optional


class ButtonRegistration:
    def __init__(self) -> None:
        self.state = "idle"
        self.deadline = 0.0
        self.timeout_s = 15.0
        self.initial: dict[tuple[str, int], int] = {}
        self.previous: dict[tuple[str, int], int] = {}
        self.devices: list[dict[str, Any]] = []
        self.found: Optional[dict[str, Any]] = None
        self.error: Optional[str] = None

    def start(self, devices: list[dict[str, Any]], timeout_s: float, now: float) -> None:
        self.state = "listening"
        self.timeout_s = max(3.0, min(60.0, float(timeout_s)))
        self.deadline = now + self.timeout_s
        self.found = None
        self.error = None
        self.devices = [dict(device) for device in devices]
        self.initial = {}
        self.previous = {}
        for device in self.devices:
            key = (str(device.get("api") or ""), int(device.get("index") or 0))
            mask = int(device.get("mask") or 0)
            self.initial[key] = mask
            self.previous[key] = mask

    def cancel(self) -> None:
        self.state = "idle"
        self.found = None
        self.error = None
        self.initial = {}
        self.previous = {}

    def poll(self, devices: list[dict[str, Any]], now: float) -> None:
        if self.state != "listening":
            return
        if now >= self.deadline:
            self.state = "timeout"
            self.error = "timeout"
            return
        seen = {(str(device.get("api") or ""), int(device.get("index") or 0)) for device in devices}
        if self.initial and not seen:
            return
        for device in devices:
            key = (str(device.get("api") or ""), int(device.get("index") or 0))
            mask = int(device.get("mask") or 0)
            previous = self.previous.get(key, self.initial.get(key, 0))
            edge = mask & ~previous
            self.previous[key] = mask
            if not edge:
                continue
            bit = edge & -edge
            number = bit.bit_length()
            self.found = {
                "api": key[0],
                "index": key[1],
                "button": number,
                "name": device.get("name") or "",
                "display_name": device.get("display_name") or device.get("name") or "",
                "vendor_id": device.get("vendor_id"),
                "product_id": device.get("product_id"),
                "buttons": device.get("buttons"),
            }
            self.state = "detected"
            self.error = None
            return

    def public(self, now: Optional[float] = None) -> dict[str, Any]:
        remaining = None
        if self.state == "listening":
            remaining = round(max(0.0, self.deadline - (now if now is not None else time.monotonic())), 1)
        return {
            "state": self.state,
            "timeout_s": self.timeout_s,
            "remaining_s": remaining,
            "button": self.found,
            "error": self.error,
        }
