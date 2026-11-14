"""Pre-race intro: once per session, no invented facts."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from telemetry.engineer_v2.contract import (
    AUDIO_DYNAMIC,
    PRIORITY_CONVERSATION,
    Fact,
    RaceFacts,
    Utterance,
    make_logical_key,
)
from telemetry.session_lifecycle import LIVE_CONFIRMED, PRE_RACE_PROVISIONAL

_GENERIC_INTRO = "Alright mate, let's go win this race."

# Order for a verified established-session intro.
_INTRO_ORDER = (
    "track_name",
    "total_laps",
    "position",
    "weather",
    "phase5_plan",
)


@dataclass
class IntroState:
    """Tracks intros and race-control lines that block a late intro."""

    spoken_keys: set[str] = field(default_factory=set)
    critical_event_seen: bool = False


class PreRaceIntro:
    """Speak at most one intro per session key before the race is underway."""

    def session_key(self, facts: RaceFacts) -> str:
        if facts.session_uid:
            return f"uid:{facts.session_uid}"
        if facts.track_id is not None:
            return f"provisional:{facts.track_id}"
        if facts.lifecycle_phase == PRE_RACE_PROVISIONAL:
            return "provisional:anonymous"
        return "idle"

    def _race_underway(self, facts: RaceFacts) -> bool:
        lap = facts.fact("live_lap")
        if lap is not None and lap.fresh:
            try:
                if int(lap.value) > 1:
                    return True
            except (TypeError, ValueError):
                pass
        sc = facts.fact("safety_car")
        if sc is not None and sc.fresh:
            label = str(sc.value or "").lower()
            if label in {"green", "none", "clear"}:
                if lap is not None and lap.fresh:
                    try:
                        if int(lap.value) >= 1:
                            return True
                    except (TypeError, ValueError):
                        pass
        return False

    def maybe_intro(
        self,
        facts: RaceFacts,
        state: IntroState,
        *,
        ptt_down: bool = False,
    ) -> Optional[Utterance]:
        if ptt_down:
            return None
        if state.critical_event_seen:
            return None
        if self._race_underway(facts):
            return None

        key = self.session_key(facts)
        if key in state.spoken_keys:
            return None

        utterance = self._build_intro(facts)
        if utterance is None:
            return None
        state.spoken_keys.add(key)
        return utterance

    def _build_intro(self, facts: RaceFacts) -> Optional[Utterance]:
        if facts.lifecycle_phase == LIVE_CONFIRMED and facts.bound_to_session:
            built = self._verified_intro(facts)
            if built is not None:
                text, used = built
                return self._utterance(text, facts, topic="intro:verified", facts_used=used)

        if facts.lifecycle_phase == PRE_RACE_PROVISIONAL and facts.track_name:
            name = facts.track_name
            text = (
                f"We're at {name}. That's from your selection, "
                "not confirmed by telemetry yet."
            )
            return self._utterance(text, facts, topic="intro:manual", facts_used=("track_name",))

        text = _GENERIC_INTRO
        return self._utterance(text, facts, topic="intro:generic")

    def _verified_intro(self, facts: RaceFacts) -> Optional[tuple[str, tuple[str, ...]]]:
        allowed = set(facts.intro_allowed_facts)
        if not allowed:
            return None

        parts: list[str] = []
        facts_used: list[str] = []

        for name in _INTRO_ORDER:
            if name not in allowed:
                continue
            if name == "phase5_plan":
                if not facts.decision_fresh or facts.action is None:
                    continue
                action = str(facts.action).replace("_", " ").lower()
                parts.append(f"Plan is {action} for now.")
                facts_used.append("action")
                continue
            if name == "track_name":
                if facts.track_name:
                    parts.append(str(facts.track_name))
                    facts_used.append("track_name")
                continue
            if name == "total_laps":
                fl = facts.fact("total_laps")
                if fl is not None and fl.fresh:
                    parts.append(f"{int(fl.value)} laps")
                    facts_used.append("total_laps")
                continue
            if name == "position":
                fl = facts.fact("position")
                if fl is not None and fl.fresh:
                    parts.append(f"P{int(fl.value)} on the grid")
                    facts_used.append("position")
                continue
            if name == "weather":
                fl = facts.fact("weather")
                if fl is not None and fl.fresh:
                    parts.append(str(fl.value).lower())
                    facts_used.append("weather")

        if not parts:
            return None
        lead = _GENERIC_INTRO.rstrip(".")
        body = ", ".join(parts)
        return f"{lead}. {body}.", tuple(facts_used)

    def _utterance(
        self,
        text: str,
        facts: RaceFacts,
        *,
        topic: str,
        facts_used: tuple[str, ...] = (),
    ) -> Utterance:
        lap = None
        live = facts.fact("live_lap")
        if live is not None:
            lap = live.value
        key = make_logical_key(
            session_uid=facts.session_uid,
            lap=lap,
            topic=topic,
            text=text,
        )
        return Utterance(
            text=text,
            priority=PRIORITY_CONVERSATION,
            audio=AUDIO_DYNAMIC,
            facts_used=facts_used,
            topic=topic,
            logical_key=key,
        )