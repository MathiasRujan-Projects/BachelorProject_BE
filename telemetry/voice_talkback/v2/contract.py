"""Request and tool shapes for one V2 turn.

Values are copies of fields already on the race context. Nothing here writes
a pit call or a database row.

Driver speech enters the live service in this order. Each stage only reads
the race context. Phase 5 remains the only writer of a pit call.

    ptt          push-to-talk opens the microphone (wheel or keyboard)
    stt          the recording becomes text; a rejected transcript is not answered
    understand   rules name an intent; an optional interpreter fills only an unknown
    dispatch     the profile chooses v1 or v2 once for this turn
    orchestrator v2 attaches read-only tool reports around the grounded answer
    answer       the sentence quotes telemetry or the current Phase 5 action
    synth        text becomes audio locally; no strategy code runs here
    audio        the arbiter plays it unless urgent radio (priority 40) holds the speakers

A driver reply is kind ``talkback`` and a requested source (typed, keyboard_ptt,
wheel_ptt, voice). An unsolicited engineer call stays kind lap_radio, damage,
or track, with source automatic. Urgent radio is priority 40 from
``telemetry.radio_delivery.playback_priority``. Talkback stays on the talkback
band (20) and never takes that band.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

# Stage names, in the order a driver utterance walks through the service.
PIPELINE = (
    "ptt",
    "stt",
    "understand",
    "dispatch",
    "orchestrator",
    "answer",
    "synth",
    "audio",
)

# Distinct from an automatic engineer call on the same feed.
TALKBACK_KIND = "talkback"
TALKBACK_PRIORITY = 20
URGENT_RADIO_PRIORITY = 40
REQUEST_SOURCES = frozenset({"typed", "keyboard_ptt", "wheel_ptt", "voice"})

# Phase 8 shadow rows and Phase 10 snapshots are evidence, never a pit call.
NOT_A_PIT_CALL = "NOT_A_PIT_CALL"
READ_ONLY = True


def talkback_delivery(
    *,
    source: str,
    turn_id: str,
    text: str,
    session_uid: Any = None,
    lap: Any = None,
) -> dict[str, Any]:
    """Identity of one driver-requested reply on the radio feed.

    ``playback_priority`` is consulted and then clamped. Quoting a box call in
    the sentence must not promote the row onto the urgent band. The event id
    is stable for the turn, so a second publish of the same turn collapses.
    ``radio_delivery_id`` is the wording id from ``stable_event_id``.
    """
    from telemetry.radio_delivery import playback_priority, stable_event_id

    chosen = source if source in REQUEST_SOURCES else "typed"
    event_id = f"talk_{turn_id}"
    message = {
        "kind": TALKBACK_KIND,
        "source": chosen,
        "text": text,
        "session_uid": session_uid,
        "lap_number": lap,
        "turn_id": turn_id,
        "event_id": event_id,
        "speak": False,
        "importance": 1,
    }
    ranked = int(playback_priority(message))
    # Quiet lines rank at 15 and a BOX action would rank at 40. A requested
    # reply stays on the talkback band either way.
    message["priority"] = TALKBACK_PRIORITY if ranked < URGENT_RADIO_PRIORITY else TALKBACK_PRIORITY
    message["radio_delivery_id"] = stable_event_id(message)
    message["solicited"] = True
    return message


@dataclass
class DriverRequest:
    text: str
    session_uid: Optional[str]
    source: str
    turn_id: str
    previous_intent: Optional[str] = None

    def public(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "session_uid": self.session_uid,
            "source": self.source,
            "turn_id": self.turn_id,
            "previous_intent": self.previous_intent,
        }


@dataclass
class ToolReport:
    name: str
    available: bool
    source: str
    session_uid: Optional[str]
    basis: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "available": self.available,
            "source": self.source,
            "session_uid": self.session_uid,
            "basis": self.basis,
            "result": self.result,
            "error": self.error,
        }
