"""Phase 5 damage authority: in-lap pulses defer BOX/STAY to the simulator brief."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from telemetry.race_engineer_message import observed_repair_reasons

_ACK_DAMAGE_CONTINUE = re.compile(
    r"(car\s+feels?\s+fine|feels?\s+fine).{0,40}(continue|without\s+repair|no\s+repair)",
    re.I,
)
_ACK_WING_OK = re.compile(
    r"(wing\s+(is\s+)?fine|damage\s+(is\s+)?ok|no\s+wing\s+problem|i(?:'ll|\s+will)\s+continue\s+without\s+repairs?)",
    re.I,
)
_CAR_DAMAGE_WORDS = re.compile(r"(damage|wing|floor|diffuser|sidepod|repair)", re.I)
_TYRE_EXCLUDE = re.compile(r"(tyre|tire)s?\s+feel", re.I)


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


def _driver_strategy_call(call: str) -> str:
    raw = " ".join(str(call or "").split()).strip().lower()
    if raw in ("stay out", "stay_out"):
        return "Strategy is to stay out."
    if raw == "box this lap":
        return "Box this lap."
    if raw.startswith("stop on lap"):
        return f"{raw[0].upper()}{raw[1:]}."
    if raw:
        return f"{raw[0].upper()}{raw[1:]}." if raw[-1] in ".!?" else f"{raw[0].upper()}{raw[1:]}."
    return "Copy, checking that."


def damage_information_line(
    repairs: list[str],
    strategy: Optional[Mapping[str, Any]],
    *,
    live_lap: Optional[int] = None,
) -> Optional[str]:
    if not repairs:
        return None
    st = strategy if isinstance(strategy, Mapping) else {}
    raw_call = str(st.get("call") or "STAY_OUT").upper()
    target = st.get("target_lap")
    try:
        target_i = int(target) if target is not None else None
    except (TypeError, ValueError):
        target_i = None
    if raw_call == "BOX" or (
        st.get("repair_front_wing")
        and target_i is not None
        and live_lap is not None
        and target_i <= int(live_lap) + 1
    ):
        call = "box this lap" if raw_call == "BOX" else f"stop on lap {target_i}"
    else:
        call = raw_call.replace("_", " ").lower()
    cost_ms: Optional[float] = None
    basis = st.get("cost_basis") if isinstance(st.get("cost_basis"), Mapping) else {}
    if isinstance(basis, Mapping) and basis.get("damage_unrepaired_ms") is not None:
        cost_ms = float(basis["damage_unrepaired_ms"])
    elif st.get("damage_unrepaired_ms_per_lap") is not None:
        cost_ms = float(st["damage_unrepaired_ms_per_lap"])
    dmg = st.get("damage") if isinstance(st.get("damage"), Mapping) else {}
    if cost_ms is None and isinstance(dmg, Mapping):
        cost_ms = dmg.get("unrepaired_ms_per_lap")
        if cost_ms is not None:
            cost_ms = float(cost_ms)
    detail = ". ".join(repairs)
    call_bit = _driver_strategy_call(call)
    if cost_ms is not None:
        return f"{detail}. {call_bit} Cost {cost_ms / 1000.0:.1f} s per lap."
    return f"{detail}. {call_bit}"


def maybe_set_damage_ack_from_driver_text(text: str, snapshot: Optional[Mapping[str, Any]]) -> bool:
    """Conversation hook: explicit car/wing damage ack only."""
    if not text or not isinstance(snapshot, Mapping):
        return False
    if _TYRE_EXCLUDE.search(text):
        return False
    explicit = bool(_ACK_DAMAGE_CONTINUE.search(text) or _ACK_WING_OK.search(text))
    if not explicit:
        return False
    if not _CAR_DAMAGE_WORDS.search(text):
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