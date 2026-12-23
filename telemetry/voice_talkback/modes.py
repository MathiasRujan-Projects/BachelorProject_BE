"""Hold and toggle push-to-talk.

Edges come from the polled button level. A second down edge inside the
debounce window is ignored so key repeat and contact bounce do not open and
close the microphone. Hold mode still closes on the matching release.
"""
from __future__ import annotations

MODES = ("hold", "toggle")


class PttMachine:
    def __init__(self, mode: str = "hold", debounce_s: float = 0.18, timeout_s: float = 20.0) -> None:
        self.mode = mode if mode in MODES else "hold"
        self.debounce_s = max(0.0, float(debounce_s))
        floor = 15.0 if self.mode == "toggle" else 1.0
        self.timeout_s = max(floor, float(timeout_s))
        self.open = False
        self.ignore_until_release = False
        self._down = False
        self._last_down = -1_000.0
        self.opened_at: float | None = None
        self.last_event: str | None = None

    def poll(self, down: bool, now: float) -> str | None:
        down = bool(down)
        if self.open and self.opened_at is not None and (now - self.opened_at) >= self.timeout_s:
            self.open = False
            self.opened_at = None
            self.ignore_until_release = True
            self._down = down
            self.last_event = "timeout"
            return "timeout"
        if self.ignore_until_release:
            self._down = down
            if not down:
                self.ignore_until_release = False
            return None
        edge_down = down and not self._down
        edge_up = (not down) and self._down
        self._down = down
        if edge_down and (now - self._last_down) < self.debounce_s:
            self.last_event = "bounce"
            return None
        if edge_down:
            self._last_down = now
        if self.mode == "hold":
            if edge_down and not self.open:
                self.open = True
                self.opened_at = now
                self.last_event = "open"
                return "open"
            if edge_up and self.open:
                self.open = False
                self.opened_at = None
                self.last_event = "close"
                return "close"
            return None
        if edge_down:
            if not self.open:
                self.open = True
                self.opened_at = now
                self.last_event = "open"
                return "open"
            self.open = False
            self.opened_at = None
            self.last_event = "close"
            return "close"
        return None

    def force_close(self, *, wait_for_release: bool) -> None:
        self.open = False
        self.opened_at = None
        self.ignore_until_release = bool(wait_for_release)
        self.last_event = "close"
