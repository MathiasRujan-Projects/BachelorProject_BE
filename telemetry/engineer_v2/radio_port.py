"""The line this layer hands to radio arbitration.

Arbitration itself is not implemented here. Another module owns whether a
line is queued, ducked, or played. Callers pass an object with
``submit_utterance(priority, topic, text)``.

Talkback stays on priority 20. Urgent operational radio is priority 40.
Quoting a Phase 5 BOX call must not promote this line onto that band, so
``submit_utterance`` on the ports in this file clamps anything above 20
down to 20.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


TALKBACK_PRIORITY = 20
URGENT_RADIO_PRIORITY = 40


@dataclass(frozen=True)
class Utterance:
    priority: int
    topic: str
    text: str

    def public(self) -> dict[str, object]:
        return {"priority": self.priority, "topic": self.topic, "text": self.text}


class RadioPort(Protocol):
    def submit_utterance(self, priority: int, topic: str, text: str) -> Utterance:
        """Accept one solicited engineer line. Do not decide a pit call."""


def clamp_priority(priority: int) -> int:
    try:
        number = int(priority)
    except (TypeError, ValueError):
        number = TALKBACK_PRIORITY
    if number >= URGENT_RADIO_PRIORITY or number > TALKBACK_PRIORITY:
        return TALKBACK_PRIORITY
    if number < 0:
        return TALKBACK_PRIORITY
    return number


class MemoryRadioPort:
    """Records submitted lines. It does not play audio and does not arbitrate."""

    def __init__(self) -> None:
        self.utterances: list[Utterance] = []

    def submit_utterance(self, priority: int, topic: str, text: str) -> Utterance:
        item = Utterance(priority=clamp_priority(priority), topic=str(topic or "unknown"), text=str(text or ""))
        self.utterances.append(item)
        return item


class NullRadioPort:
    """Drops the line after clamping. Used when the caller only wants the text."""

    def submit_utterance(self, priority: int, topic: str, text: str) -> Utterance:
        return Utterance(priority=clamp_priority(priority), topic=str(topic or "unknown"), text=str(text or ""))
