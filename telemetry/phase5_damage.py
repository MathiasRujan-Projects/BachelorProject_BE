"""Phase 5 damage authority: in-lap pulses defer BOX/STAY to the simulator brief."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from telemetry.race_engineer_message import observed_repair_reasons

_ACK_PHRASES = re.compile(
    r"(car\s+feels?\s+fine|feels?\s+fine|i\s+continue|keep\s+going|no\s+wing\s+problem|damage\s+ok)",
    re.I,
)
_ACK_CONTEXT = re.compile(r"(damage|wing|floor|diffuser|sidepod|repair)", re.I)


def worst_damage_pct(car_damage: Optional[Mapping[str, Any]]) -> int:
    """Highest observed damage percentage on the car (UDP keys)."""
    cd = car_damage if isinstance(car_damage, Mapping) else {}
    worst = 0
    for key in (
        "front_wing_damage",
        "rear_wing_damage",
        "floor_damage",
        "diffuser_damage",
        "sidepod_damage",
    ):
        raw = cd.get(key)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value > worst:
            worst = value
    return worst


def phase5_call_from_brief(brief: Optional[Mapping[str, Any]]) -> Optional[str]:
    if not isinstance(brief, Mapping):
        return None
    strategy = brief.get("strategy")
    if isinstance(strategy, Mapping):
        call = strategy.get("call")
        if call in ("BOX", "STAY_OUT"):
            return str(call)
    action = brief.get("action")
    if action in ("BOX", "STAY_OUT"):
        return str(action)
    decision = brief.get("decision")
    if isinstance(decision, Mapping) and decision.get("action") in ("BOX", "STAY_OUT"):
        return str(decision["action"])
    return None


def inlap_decision_action(
    *,
    brief: Optional[Mapping[str, Any]],
    last_decision: Optional[Mapping[str, Any]],
    repairs: list[str],
) -> Optional[str]:
    """Observed damage never overrides Phase 5 optional call."""
    phase5 = phase5_call_from_brief(brief)
    if phase5 is not None:
        return phase5
    raw = (last_decision or {}).get("action")
    return str(raw) if raw else None


@dataclass
class DamagePulseState:
    """Once-per-incident damage radio; re-arm only when damage worsens."""

    damage_ack: bool = False
    aired_worst_pct: Optional[int] = None
    incident_peak_pct: Optional[int] = None

    def clear_incident(self) -> None:
        self.damage_ack = False
        self.aired_worst_pct = None
        self.incident_peak_pct = None

    def set_damage_ack(self, ack: bool = True) -> None:
        self.damage_ack = ack

    def note_worst(self, worst_pct: int) -> None:
        if worst_pct <= 0:
            return
        peak = self.incident_peak_pct
        if peak is None or worst_pct > peak:
            if self.damage_ack and self.aired_worst_pct is not None and worst_pct > self.aired_worst_pct:
                self.damage_ack = False
            self.incident_peak_pct = worst_pct

    def should_air_damage_radio(self, repairs: list[str], worst_pct: int) -> bool:
        if not repairs:
            self.clear_incident()
            return False
        self.note_worst(worst_pct)
        if self.damage_ack:
            return False
        aired = self.aired_worst_pct
        if aired is None or worst_pct > aired:
            self.aired_worst_pct = worst_pct
            return True
        return False


_ACK_BY_SESSION: dict[tuple[str, int], DamagePulseState] = {}


def _session_key(session_uid: Any, vehicle_idx: Any) -> tuple[str, int]:
    return (str(session_uid or ""), int(vehicle_idx or 0))


def damage_pulse_state(session_uid: Any, vehicle_idx: Any) -> DamagePulseState:
    key = _session_key(session_uid, vehicle_idx)
    state = _ACK_BY_SESSION.get(key)
    if state is None:
        state = DamagePulseState()
        _ACK_BY_SESSION[key] = state
    return state


def set_damage_ack(session_uid: Any, vehicle_idx: Any, *, ack: bool = True) -> None:
    damage_pulse_state(session_uid, vehicle_idx).set_damage_ack(ack)


def clear_damage_ack(session_uid: Any, vehicle_idx: Any) -> None:
    damage_pulse_state(session_uid, vehicle_idx).clear_incident()


def maybe_set_damage_ack_from_driver_text(text: str, snapshot: Optional[Mapping[str, Any]]) -> bool:
    """Conversation hook: 'car feels fine, I continue' suppresses damage nag."""
    if not text or not isinstance(snapshot, Mapping):
        return False
    if not _ACK_PHRASES.search(text):
        return False
    if not _ACK_CONTEXT.search(text):
        cd = snapshot.get("car_damage")
        if not observed_repair_reasons(cd if isinstance(cd, Mapping) else None):
            return False
    uid = snapshot.get("session_uid")
    idx = snapshot.get("player_car_index")
    set_damage_ack(uid, idx, ack=True)
    return True


def reset_damage_session_store() -> None:
    """Test helper."""
    _ACK_BY_SESSION.clear()