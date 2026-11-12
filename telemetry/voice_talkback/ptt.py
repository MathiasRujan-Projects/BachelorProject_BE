"""Keyboard and steering-wheel push-to-talk.

Holding the control does not start a second recording. Releasing it ends the
one that is open. The wheel is ignored until a button number is configured.
"""
from __future__ import annotations

import logging
from typing import Callable, Optional, Protocol

logger = logging.getLogger("telemetry.voice_talkback.ptt")


class InputPoller(Protocol):
    def key_down(self, vk: int) -> bool: ...

    def wheel_buttons(self) -> Optional[int]: ...


class PushToTalk:
    def __init__(
        self,
        *,
        vk: int,
        wheel_button: Optional[int],
        poller: InputPoller,
        on_press: Callable[[], None],
        on_release: Callable[[], None],
    ) -> None:
        self.vk = int(vk)
        self.wheel_button = wheel_button if wheel_button and wheel_button >= 1 else None
        self.poller = poller
        self.on_press = on_press
        self.on_release = on_release
        self.holding = False
        self.presses = 0
        self.releases = 0
        self.wheel_connected = True
        self._announced_loss = False

    def poll_once(self) -> None:
        down = self._held()
        if down and not self.holding:
            self.holding = True
            self.presses += 1
            self.on_press()
            return
        if not down and self.holding:
            self.holding = False
            self.releases += 1
            self.on_release()

    def _held(self) -> bool:
        key = bool(self.poller.key_down(self.vk))
        if self.wheel_button is None:
            return key
        mask = self.poller.wheel_buttons()
        if mask is None:
            if self.wheel_connected:
                self.wheel_connected = False
                if not self._announced_loss:
                    self._announced_loss = True
                    logger.warning("steering-wheel PTT lost the device; keyboard PTT remains")
            return key
        self.wheel_connected = True
        self._announced_loss = False
        bit = 1 << (self.wheel_button - 1)
        return key or bool(int(mask) & bit)
