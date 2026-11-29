"""Shared Race Engineer V2 contract.

Package A owns this module. Packages B and C import it. New fields may be
added. Existing names and meanings stay.

A spoken number has to be a Fact from verified telemetry, a fresh Phase 5
brief, or a calculation named in ``Fact.source``. Missing and stale inputs
are absent (``None``) and listed in ``RaceFacts.unknown``. Nothing here
chooses BOX or STAY_OUT, and nothing here talks to a network or a database.
"""
from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

LAP_RIVAL_CONTEXT_MAX_LAPS = 2
LAP_RIVAL_CONTEXT_MAX_S = 90.0

# Playback bands. Same scale as telemetry.voice_talkback.audio_bus.
PRIORITY_CRITICAL = 40
PRIORITY_URGENT = 30
PRIORITY_CUE = 25
PRIORITY_CONVERSATION = 20
PRIORITY_COMMENTARY = 15
PRIORITY_INFO = 10

AUDIO_RECORDED = "recorded"
AUDIO_DYNAMIC = "dynamic"
AUDIO_NONE = "none"
AUDIO_KINDS = frozenset({AUDIO_RECORDED, AUDIO_DYNAMIC, AUDIO_NONE})

REFERENT_CAR_BEHIND = "car_behind"
REFERENT_CAR_AHEAD = "car_ahead"
REFERENT_PIT = "pit"
REFERENT_TYRES = "tyres"
REFERENTS = frozenset(
    {REFERENT_CAR_BEHIND, REFERENT_CAR_AHEAD, REFERENT_PIT, REFERENT_TYRES}
)

# How many questions and spoken topics Dialogue keeps.
RECENT_LIMIT = 8

# Sources the builder stamps on a calculation. The formula lives in context.py.
SOURCE_PACE_DELTA = "calc:last_lap_delta"
SOURCE_GAP_TREND = "calc:gap_trend"

# Live facts the builder must fill or name in unknown. Order is stable.
LIVE_FACT_NAMES = (
    "position",
    "gap_ahead_s",
    "gap_behind_s",
    "car_ahead",
    "car_behind",
    "player_last_lap_ms",
    "live_lap",
    "completed_lap",
    "total_laps",
    "tyre_compound",
    "tyre_wear",
    "tyre_age",
    "fuel_surplus_laps",
    "ers_pct",
    "weather",
    "safety_car",
    "damage",
    "penalties",
    "warnings",
)

# Nested readings on a car. Listed in unknown as ``car_behind.last_lap_ms``.
CAR_DETAIL_NAMES = (
    "last_lap_ms",
    "pace_delta_per_lap_ms",
)

# Copied from the Phase 5 brief. All of these are absent when the brief is
# not fresh, and each missing one is named in unknown.
DECISION_FACT_NAMES = (
    "action",
    "reason",
    "box_source",
    "pit_window",
    "target_lap",
    "call_reason",
    "radio_action",
)

# Present only when a previous RaceFacts was supplied and both gaps exist.
TREND_FACT_NAMES = (
    "gap_ahead_trend_s",
    "gap_behind_trend_s",
)


@dataclass(frozen=True)
class Fact:
    """One value that is allowed to be spoken.

    ``value`` is the reading. ``source`` names where it came from
    (``observed_udp``, ``live_udp``, ``phase5_brief``, ``calc:last_lap_delta``).
    ``fresh`` is true only when that source's clock says the reading is current.
    ``unit`` is ``s``, ``ms``, ``laps``, ``pct``, ``position``, or None for a label.
    """

    value: Any
    source: str
    fresh: bool = True
    unit: Optional[str] = None

    def public(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "source": self.source,
            "fresh": self.fresh,
            "unit": self.unit,
        }


@dataclass(frozen=True)
class CarRef:
    """The car immediately ahead or behind.

    Identity is set only from a fresh observed progress snapshot.
    ``last_lap_ms`` is that car's official last lap when the time is a real lap.
    ``pace_delta_per_lap_ms`` is set only when both last laps can be compared.
    The builder documents the formula and stamps ``calc:last_lap_delta``.

    ``source`` ``leading`` means there is no car ahead. That is a known
    answer, not a missing fact. Detail fields stay None and are not unknown.
    """

    vehicle_idx: Optional[int] = None
    name: Optional[str] = None
    position: Optional[int] = None
    last_lap_ms: Optional[Fact] = None
    pace_delta_per_lap_ms: Optional[Fact] = None
    source: str = "missing"
    fresh: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "vehicle_idx": self.vehicle_idx,
            "name": self.name,
            "position": self.position,
            "last_lap_ms": None if self.last_lap_ms is None else self.last_lap_ms.public(),
            "pace_delta_per_lap_ms": None
            if self.pace_delta_per_lap_ms is None
            else self.pace_delta_per_lap_ms.public(),
            "source": self.source,
            "fresh": self.fresh,
        }


@dataclass(frozen=True)
class SpokenFact:
    """One fact value that was actually spoken, kept so a later turn can avoid repeating it."""

    name: str
    value: Any


@dataclass(frozen=True)
class SpokenTopic:
    """A topic the engineer already said, with the fact values inside that sentence."""

    topic: str
    facts: tuple[SpokenFact, ...] = ()
    text: str = ""
    lap_at_turn: Optional[int] = None

    def public(self) -> dict[str, Any]:
        return {
            "topic": self.topic,
            "facts": {item.name: item.value for item in self.facts},
            "text": self.text,
            "lap_at_turn": self.lap_at_turn,
        }


@dataclass
class RaceFacts:
    """Read-only picture for one moment. Absent facts are None and named in ``unknown``."""

    session_uid: Optional[str] = None
    lifecycle_phase: str = "idle"
    bound_to_session: bool = False
    track_id: Optional[int] = None
    track_name: Optional[str] = None
    # Fact names an intro may quote. Empty before UDP unless the driver confirmed a circuit.
    intro_allowed_facts: tuple[str, ...] = ()

    position: Optional[Fact] = None
    gap_ahead_s: Optional[Fact] = None
    gap_behind_s: Optional[Fact] = None
    gap_ahead_trend_s: Optional[Fact] = None
    gap_behind_trend_s: Optional[Fact] = None
    car_ahead: Optional[CarRef] = None
    car_behind: Optional[CarRef] = None
    player_last_lap_ms: Optional[Fact] = None
    live_lap: Optional[Fact] = None
    completed_lap: Optional[Fact] = None
    total_laps: Optional[Fact] = None
    tyre_compound: Optional[Fact] = None
    tyre_wear: Optional[Fact] = None
    tyre_age: Optional[Fact] = None
    fuel_surplus_laps: Optional[Fact] = None
    ers_pct: Optional[Fact] = None
    weather: Optional[Fact] = None
    safety_car: Optional[Fact] = None
    damage: Optional[Fact] = None
    penalties: Optional[Fact] = None
    warnings: Optional[Fact] = None

    # Phase 5 decision. Content fields are None when ``decision_fresh`` is false.
    action: Optional[str] = None
    reason: Optional[str] = None
    box_source: Optional[str] = None
    pit_window: Optional[dict[str, Any]] = None
    target_lap: Optional[int] = None
    call_reason: Optional[str] = None
    decision_fresh: bool = False
    decision_age_s: Optional[float] = None
    # Spoken code after the green-flag remap. ``action`` stays the operational call.
    radio_action: Optional[str] = None

    unknown: list[str] = field(default_factory=list)

    def fact(self, name: str) -> Optional[Fact]:
        value = getattr(self, name, None)
        return value if isinstance(value, Fact) else None

    def public(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "session_uid": self.session_uid,
            "lifecycle_phase": self.lifecycle_phase,
            "bound_to_session": self.bound_to_session,
            "track_id": self.track_id,
            "track_name": self.track_name,
            "intro_allowed_facts": list(self.intro_allowed_facts),
            "decision_fresh": self.decision_fresh,
            "decision_age_s": self.decision_age_s,
            "action": self.action,
            "reason": self.reason,
            "box_source": self.box_source,
            "pit_window": None if self.pit_window is None else dict(self.pit_window),
            "target_lap": self.target_lap,
            "call_reason": self.call_reason,
            "radio_action": self.radio_action,
            "unknown": list(self.unknown),
        }
        for name in LIVE_FACT_NAMES:
            if name in ("car_ahead", "car_behind"):
                continue
            item = getattr(self, name)
            body[name] = None if item is None else item.public()
        for name in TREND_FACT_NAMES:
            item = getattr(self, name)
            body[name] = None if item is None else item.public()
        body["car_ahead"] = None if self.car_ahead is None else self.car_ahead.public()
        body["car_behind"] = None if self.car_behind is None else self.car_behind.public()
        return body


@dataclass(frozen=True)
class Utterance:
    """One thing the engineer may say.

    ``priority`` 40 is critical recorded radio. 20 is a conversation reply.
    ``audio`` is ``recorded``, ``dynamic``, or ``none``.
    ``facts_used`` names the RaceFacts fields the sentence quoted.
    ``say_unknown`` names facts the sentence admitted it does not have.
    ``topic`` is the silence-policy key. ``logical_key`` is the arbiter identity.
    """

    text: str
    priority: int = PRIORITY_CONVERSATION
    audio: str = AUDIO_NONE
    facts_used: tuple[str, ...] = ()
    say_unknown: tuple[str, ...] = ()
    topic: str = ""
    logical_key: str = ""

    def __post_init__(self) -> None:
        if self.audio not in AUDIO_KINDS:
            raise ValueError(f"audio must be one of {sorted(AUDIO_KINDS)}")

    def public(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "priority": self.priority,
            "audio": self.audio,
            "facts_used": list(self.facts_used),
            "say_unknown": list(self.say_unknown),
            "topic": self.topic,
            "logical_key": self.logical_key,
        }


@dataclass
class LapRivalRef:
    """Last opponent referenced on a lap-time turn (OPPONENT_LAP / RIVAL_LAP_DELTA)."""

    vehicle_idx: Optional[int] = None
    name: Optional[str] = None
    race_number: Optional[int] = None


@dataclass
class Dialogue:
    """What the driver and the engineer already said in this session.

    ``last_referent`` is ``car_behind``, ``car_ahead``, ``pit``, or ``tyres``.
    A follow-up such as "Is he faster than us?" uses that referent.
    ``recent_spoken`` stores the topic and the fact values that were spoken.
    """

    last_referent: Optional[str] = None
    recent_questions: list[str] = field(default_factory=list)
    recent_spoken: list[SpokenTopic] = field(default_factory=list)
    last_understood_intent: Optional[str] = None
    last_lap_rival: Optional[LapRivalRef] = None
    lap_rival_noted_at_lap: Optional[int] = field(default=None, repr=False)
    lap_rival_noted_at_monotonic: Optional[float] = field(default=None, repr=False)

    def clear_lap_rival_context(self) -> None:
        self.last_understood_intent = None
        self.last_lap_rival = None
        self.lap_rival_noted_at_lap = None
        self.lap_rival_noted_at_monotonic = None

    def refresh_lap_rival_context(self, live_lap: Optional[int] = None) -> None:
        """Drop stale opponent lap memory after a few laps or ~90s."""
        if self.last_lap_rival is None and self.last_understood_intent not in (
            "RIVAL_LAP_DELTA",
            "OPPONENT_LAP",
        ):
            return
        if self.lap_rival_noted_at_monotonic is not None:
            if time.monotonic() - float(self.lap_rival_noted_at_monotonic) > LAP_RIVAL_CONTEXT_MAX_S:
                self.clear_lap_rival_context()
                return
        if (
            live_lap is not None
            and self.lap_rival_noted_at_lap is not None
            and int(live_lap) - int(self.lap_rival_noted_at_lap) >= LAP_RIVAL_CONTEXT_MAX_LAPS
        ):
            self.clear_lap_rival_context()

    def note_question(self, text: str, referent: Optional[str] = None) -> None:
        clean = " ".join(str(text or "").split())
        if clean:
            self.recent_questions.append(clean)
            del self.recent_questions[:-RECENT_LIMIT]
        if referent in REFERENTS:
            self.last_referent = referent

    def note_spoken(
        self,
        topic: str,
        facts: Optional[tuple[SpokenFact, ...]] = None,
        text: str = "",
        *,
        lap_at_turn: Optional[int] = None,
    ) -> None:
        self.recent_spoken.append(
            SpokenTopic(
                topic=topic,
                facts=tuple(facts or ()),
                text=text,
                lap_at_turn=lap_at_turn,
            )
        )
        del self.recent_spoken[:-RECENT_LIMIT]
        if topic in REFERENTS:
            self.last_referent = topic

    def spoken_value(self, topic: str, name: str) -> Any:
        """The latest value spoken for ``name`` on ``topic``, or None."""
        for item in reversed(self.recent_spoken):
            if item.topic != topic:
                continue
            for fact in item.facts:
                if fact.name == name:
                    return fact.value
        return None

    def previous_understanding(self) -> Optional[Any]:
        """Rules understander context from the last fast-path lap / gap turn."""
        self.refresh_lap_rival_context()
        if not self.last_understood_intent:
            return None
        from telemetry.voice_talkback.understand import Understanding

        return Understanding(self.last_understood_intent, follow_up=True)

    def note_turn_context(
        self,
        intent: str,
        question: str,
        *,
        rival: Optional[LapRivalRef] = None,
        live_lap: Optional[int] = None,
    ) -> None:
        del question  # logged via ``note_question`` on the turn path
        self.refresh_lap_rival_context(live_lap)
        if intent in ("RIVAL_LAP_DELTA", "OPPONENT_LAP"):
            self.last_understood_intent = intent
            self.lap_rival_noted_at_lap = live_lap
            self.lap_rival_noted_at_monotonic = time.monotonic()
            if rival is not None:
                self.last_lap_rival = rival
            return
        self.clear_lap_rival_context()

    def note_lap_turn(
        self,
        intent: str,
        question: str,
        *,
        rival: Optional[LapRivalRef] = None,
    ) -> None:
        self.note_turn_context(intent, question, rival=rival)

    def public(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "last_referent": self.last_referent,
            "recent_questions": list(self.recent_questions),
            "recent_spoken": [item.public() for item in self.recent_spoken],
        }
        if self.last_understood_intent:
            out["last_understood_intent"] = self.last_understood_intent
        if self.last_lap_rival is not None:
            out["last_lap_rival"] = {
                "vehicle_idx": self.last_lap_rival.vehicle_idx,
                "name": self.last_lap_rival.name,
                "race_number": self.last_lap_rival.race_number,
            }
        return out


def make_logical_key(
    *,
    session_uid: Any = None,
    lap: Any = None,
    topic: str = "",
    text: str = "",
    action: str = "",
) -> str:
    """Identity of one utterance. The same sentence is the same key.

    Field order matches ``audio_bus.logical_key``: session, lap, kind, action, text.
    ``topic`` fills the kind slot. The digest is 24 hex characters.
    """
    raw = "|".join(
        [
            "" if session_uid is None else str(session_uid),
            "" if lap is None else str(lap),
            topic.strip(),
            action.strip(),
            " ".join(str(text or "").split()),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def make_driver_turn_logical_key(event_id: str) -> str:
    """One key per driver turn so identical answers to different questions are not deduped."""
    ident = str(event_id or "").strip()
    if not ident:
        ident = uuid.uuid4().hex[:24]
    return "turn:" + hashlib.sha256(ident.encode("utf-8")).hexdigest()[:24]


def is_driver_turn_logical(logical_key: str) -> bool:
    return str(logical_key or "").startswith("turn:")


def make_radio_check_logical_key(event_id: str) -> str:
    """Per-request key so ``Loud and clear.`` is never blocked by an old claim."""
    ident = str(event_id or "").strip()
    if not ident:
        ident = uuid.uuid4().hex[:24]
    return "radio_check:" + hashlib.sha256(ident.encode("utf-8")).hexdigest()[:24]


def is_radio_check_logical(logical_key: str) -> bool:
    return str(logical_key or "").startswith("radio_check:")
