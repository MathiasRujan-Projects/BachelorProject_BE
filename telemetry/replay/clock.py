"""Session-time clock for replay. Production loops do not use this module.

``run_loop`` and the radio planner keep ``time.monotonic`` and ``time.sleep``.
A replay passes a ``ReplayClock`` as ``clock`` and ``sleep``. The reading
moves only when the caller advances it, by game session time or by hand.
Speed does not change the reading: one session second is one clock second
at 1x and at 10x, so an in-lap pulse and the planner pause land on the same
session timestamps. ``wall_delay`` is the real wait for that step
(``session_dt / speed``). This object never calls ``time.sleep``.

These stay on the wall clock, because nothing here is passed into them:
the arbiter, the lease, audio_bus, and talkback service PTT polling.
10x is not valid for audio or latency checks. Run those at 1x.

``LAP_RECORD_WAIT_POLLS`` counts polls, not seconds. Keep ``poll_interval``
in session seconds and let ``sleep`` advance this clock. Do not shrink the
interval to imitate 10x: that would spend the poll budget over less session
time. Speed belongs in ``wall_delay``.
"""
from __future__ import annotations

import math

WALL_CLOCK_COMPONENTS: tuple[str, ...] = (
    "arbiter",
    "lease",
    "audio_bus",
    "talkback service PTT polling",
)

TIMING_NOTE = (
    "These stay on the wall clock: the arbiter, the lease, audio_bus, "
    "and talkback service PTT polling. 10x is not valid for audio or "
    "latency checks. Run timing-sensitive checks at 1x."
)

POLL_WAIT_NOTE = (
    "LAP_RECORD_WAIT_POLLS counts polls, not seconds. "
    "A faster clock does not shorten that wait. "
    "Keep poll_interval in session seconds; put speed in wall_delay."
)


class ReplayClock:
    """Monotonic stand-in whose reading follows game session time.

    ``time()`` and calling the clock return the same reading. ``sleep``
    records the delay and advances the reading by that many seconds. It
    does not block. ``advance`` moves the clock by hand. ``advance_session``
    moves it by game session time. ``speed`` is stored for ``wall_delay``
    and does not scale the reading.
    """

    def __init__(self, start: float = 0.0) -> None:
        origin = float(start)
        if not math.isfinite(origin):
            raise ValueError("start must be finite")
        self._now = origin
        self._speed = 1.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self._now

    def __call__(self) -> float:
        return self._now

    def advance(self, seconds: float) -> float:
        """Move forward by ``seconds``. Returns the new reading."""
        step = float(seconds)
        if not math.isfinite(step) or step < 0:
            raise ValueError("ReplayClock only moves forward")
        self._now += step
        return self._now

    def advance_session(self, session_dt: float, *, speed: float = 1.0) -> float:
        """Advance by ``session_dt`` seconds of game session time.

        ``speed`` does not change how far the clock moves. A 20 s in-lap
        pulse therefore fires at the same session time at 1x and at 10x.
        """
        step = float(session_dt)
        rate = float(speed)
        if not math.isfinite(step):
            raise ValueError("session_dt must be finite")
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError("speed must be a finite number greater than 0")
        self._speed = rate
        return self.advance(step)

    def wall_delay(self, session_dt: float, *, speed: float | None = None) -> float:
        """Wall seconds for one session step. 10x of 20 s is 2 s."""
        step = float(session_dt)
        rate = self._speed if speed is None else float(speed)
        if not math.isfinite(step) or step < 0:
            raise ValueError("session_dt must be a non-negative finite number")
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError("speed must be a finite number greater than 0")
        return step / rate

    def sleep(self, seconds: float) -> None:
        """Injected ``time.sleep``. Records the delay and advances the clock."""
        delay = float(seconds)
        if not math.isfinite(delay) or delay < 0:
            raise ValueError("sleep length must be non-negative")
        self.sleeps.append(delay)
        self.advance(delay)
