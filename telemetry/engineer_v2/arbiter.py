"""In-memory radio arbiter mirroring audio_bus claim rules."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from telemetry.engineer_v2.contract import (
    AUDIO_DYNAMIC,
    PRIORITY_CONVERSATION,
    PRIORITY_CRITICAL,
    Utterance,
    is_driver_turn_logical,
    is_radio_check_logical,
    make_logical_key,
)
from telemetry.radio_delivery import library_voice_id

CRITICAL = PRIORITY_CRITICAL
TALKBACK = PRIORITY_CONVERSATION

Clock = Callable[[], float]


@dataclass
class PlaybackToken:
    token_id: str
    utterance: Utterance
    priority: int
    generation: str
    owner: str
    until: float
    state: str = "playing"


@dataclass
class ArbiterDecision:
    granted: bool
    reason: str = ""
    preempted: bool = False
    queued: bool = False
    token_id: Optional[str] = None


@dataclass
class RadioArbiter:
    """Schedules utterances with one active playback token."""

    clock: Clock = field(default_factory=lambda: __import__("time").time)
    engineer_voice_id: str = ""
    allow_robotic_fallback: bool = False
    ptt_down: bool = False
    events: list[dict[str, Any]] = field(default_factory=list)
    _active: Optional[PlaybackToken] = None
    _queue: list[PlaybackToken] = field(default_factory=list)
    _logical_seen: set[str] = field(default_factory=set)
    _played_critical: set[str] = field(default_factory=set)
    max_concurrent: int = 0
    _concurrent_peak: int = 0

    def __post_init__(self) -> None:
        if not self.engineer_voice_id:
            self.engineer_voice_id = library_voice_id()

    def _log(self, kind: str, **fields: Any) -> None:
        row = {"kind": kind, "utc": self.clock(), **fields}
        self.events.append(row)

    def _logical(self, utterance: Utterance) -> str:
        if utterance.logical_key:
            return utterance.logical_key
        return make_logical_key(topic=utterance.topic, text=utterance.text)

    def submit(
        self,
        utterance: Utterance,
        *,
        owner: str = "engineer_v2",
        voice_id: Optional[str] = None,
        duration_s: float = 3.0,
    ) -> ArbiterDecision:
        logical = self._logical(utterance)
        if (
            logical in self._logical_seen
            and not is_driver_turn_logical(logical)
            and not is_radio_check_logical(logical)
        ):
            self._log("denied", reason="duplicate_logical", logical=logical)
            return ArbiterDecision(granted=False, reason="duplicate_logical")

        if utterance.audio == AUDIO_DYNAMIC and voice_id:
            if voice_id != self.engineer_voice_id and not self.allow_robotic_fallback:
                self._log("denied", reason="voice_mismatch", voice_id=voice_id)
                return ArbiterDecision(granted=False, reason="voice_mismatch")

        priority = int(utterance.priority)
        critical = priority >= CRITICAL

        if self.ptt_down and not critical and priority < CRITICAL:
            if priority <= TALKBACK:
                self._enqueue(utterance, owner, priority, logical, duration_s)
                self._log("queued", reason="ptt_hold", priority=priority)
                return ArbiterDecision(granted=False, reason="ptt_hold", queued=True)
            self._log("denied", reason="ptt_hold", priority=priority)
            return ArbiterDecision(granted=False, reason="ptt_hold")

        active = self._active
        now = self.clock()

        if active is not None and now >= active.until:
            self._finish_active("expired")
            active = None

        if active is not None:
            if priority > active.priority:
                self._finish_active("preempted")
                self._log(
                    "preempt",
                    old=active.utterance.text,
                    new=utterance.text,
                    old_priority=active.priority,
                    new_priority=priority,
                )
                token = self._start(utterance, owner, priority, logical, duration_s)
                return ArbiterDecision(
                    granted=True,
                    preempted=True,
                    token_id=token.token_id,
                )
            if priority == active.priority:
                self._enqueue(utterance, owner, priority, logical, duration_s)
                self._log("queued", reason="equal_priority", priority=priority)
                return ArbiterDecision(granted=False, reason="busy", queued=True)
            if critical:
                self._enqueue_front(utterance, owner, priority, logical, duration_s)
                self._log("queued", reason="behind_higher", priority=priority)
                return ArbiterDecision(granted=False, reason="busy", queued=True)
            self._enqueue(utterance, owner, priority, logical, duration_s)
            self._log("queued", reason="lower_priority", priority=priority)
            return ArbiterDecision(granted=False, reason="busy", queued=True)

        token = self._start(utterance, owner, priority, logical, duration_s)
        return ArbiterDecision(granted=True, token_id=token.token_id)

    def tick(self) -> None:
        """Advance playback when the active token expires and drain the queue."""
        now = self.clock()
        if self._active is not None and now >= self._active.until:
            self._finish_active("played")
        if self._active is not None:
            return
        if not self._queue:
            return
        if self.ptt_down:
            head = self._queue[0]
            if head.priority < CRITICAL:
                return
        next_token = self._queue.pop(0)
        self._activate(next_token)

    def finish(self, token_id: str, *, state: str = "played") -> None:
        if self._active is not None and self._active.token_id == token_id:
            self._finish_active(state)
            self.tick()

    def active_count(self) -> int:
        return 1 if self._active is not None else 0

    def _start(
        self,
        utterance: Utterance,
        owner: str,
        priority: int,
        logical: str,
        duration_s: float,
    ) -> PlaybackToken:
        token = PlaybackToken(
            token_id=uuid.uuid4().hex,
            utterance=utterance,
            priority=priority,
            generation=uuid.uuid4().hex,
            owner=owner,
            until=self.clock() + max(0.2, float(duration_s)),
        )
        self._logical_seen.add(logical)
        self._activate(token)
        if priority >= CRITICAL:
            self._played_critical.add(logical)
        self._log(
            "started",
            token_id=token.token_id,
            priority=priority,
            text=utterance.text,
            logical=logical,
        )
        return token

    def _activate(self, token: PlaybackToken) -> None:
        self._active = token
        self._concurrent_peak = max(self._concurrent_peak, 1)
        self.max_concurrent = max(self.max_concurrent, self._concurrent_peak)

    def _enqueue(
        self,
        utterance: Utterance,
        owner: str,
        priority: int,
        logical: str,
        duration_s: float,
    ) -> PlaybackToken:
        if logical in self._logical_seen:
            return PlaybackToken(
                token_id="",
                utterance=utterance,
                priority=priority,
                generation="",
                owner=owner,
                until=0,
            )
        token = PlaybackToken(
            token_id=uuid.uuid4().hex,
            utterance=utterance,
            priority=priority,
            generation=uuid.uuid4().hex,
            owner=owner,
            until=self.clock() + max(0.2, float(duration_s)),
        )
        self._logical_seen.add(logical)
        if priority < CRITICAL:
            self._queue.append(token)
        else:
            self._queue.insert(0, token)
        return token

    def _enqueue_front(
        self,
        utterance: Utterance,
        owner: str,
        priority: int,
        logical: str,
        duration_s: float,
    ) -> None:
        self._enqueue(utterance, owner, priority, logical, duration_s)
        if self._queue:
            token = self._queue.pop()
            self._queue.insert(0, token)

    def _finish_active(self, state: str) -> None:
        active = self._active
        if active is None:
            return
        self._log(
            "finished",
            token_id=active.token_id,
            state=state,
            text=active.utterance.text,
        )
        self._active = None
        if state == "preempted":
            pass