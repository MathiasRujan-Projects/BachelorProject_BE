"""Proactive silence policy. Pure function, no timers."""
from __future__ import annotations

from typing import Any, Optional

from telemetry.battle_radio import BATTLE_ENTER_MS, obvious_battle, update_battle
from telemetry.engineer_v2.contract import (
    AUDIO_DYNAMIC,
    AUDIO_RECORDED,
    PRIORITY_COMMENTARY,
    PRIORITY_CRITICAL,
    Dialogue,
    Fact,
    RaceFacts,
    SpokenFact,
    Utterance,
    make_logical_key,
)

FUEL_LOW_LAPS = 2.0
ERS_LOW_PCT = 15.0
GAP_REPORT_NEAR_S = 1.5
GAP_REPORT_FAR_S = 2.5
WEAR_HIGH_PCT = 75.0
PACE_JUMP_MS = 400.0

_GAP_TOPIC_AHEAD = "gap_ahead"
_GAP_TOPIC_BEHIND = "gap_behind"
_TOPIC_SC = "safety_car"
_TOPIC_DAMAGE = "damage"
_TOPIC_PENALTY = "penalty"
_TOPIC_WINDOW = "pit_window"
_TOPIC_FUEL = "fuel"
_TOPIC_ERS = "ers"
_TOPIC_WEAR = "tyre_wear"
_TOPIC_MANDATORY = "mandatory_stop"
_TOPIC_PACE_BEHIND = "pace_behind"

_SC_DEPLOY_LABELS = frozenset(
    {"safety_car", "sc", "vsc", "virtual_safety_car", "red_flag", "red"}
)
_SC_END_LABELS = frozenset({"green", "clear", "none"})
_SC_LABELS = _SC_DEPLOY_LABELS | _SC_END_LABELS


def decide(
    previous_facts: Optional[RaceFacts],
    facts: RaceFacts,
    dialogue: Dialogue,
    ptt_down: bool,
    *,
    battle_state: Optional[dict[str, Any]] = None,
) -> list[Utterance]:
    """Return zero or more proactive utterances for this tick."""
    out: list[Utterance] = []
    out.extend(_critical_lines(previous_facts, facts, dialogue))

    if ptt_down:
        return out

    if previous_facts is None:
        return out

    battle = battle_state if isinstance(battle_state, dict) else _battle_from_facts(previous_facts, facts)

    checks = (
        _pit_window_change(previous_facts, facts, dialogue),
        _gap_ahead_crossing(previous_facts, facts, dialogue, battle),
        _gap_behind_crossing(previous_facts, facts, dialogue, battle),
        _pace_behind_jump(previous_facts, facts, dialogue, battle),
        _wear_slope(previous_facts, facts, dialogue),
        _fuel_threshold(previous_facts, facts, dialogue),
        _ers_threshold(previous_facts, facts, dialogue),
        _new_damage(previous_facts, facts, dialogue),
        _new_penalty(previous_facts, facts, dialogue),
        _mandatory_stop(previous_facts, facts, dialogue),
    )
    for item in checks:
        if item is None:
            continue
        if _already_spoken(dialogue, item):
            if item.topic == _TOPIC_FUEL and _fuel_surplus_respeak_allowed(dialogue, facts):
                pass
            else:
                continue
        out.append(item)
    return out


def _lap_number(facts: RaceFacts) -> Any:
    live = facts.fact("live_lap")
    if live is not None:
        return live.value
    comp = facts.fact("completed_lap")
    if comp is not None:
        return comp.value
    return None


def _battle_from_facts(prev: RaceFacts, facts: RaceFacts) -> dict[str, Any]:
    gap_a = facts.gap_ahead_s
    gap_b = facts.gap_behind_s
    ahead_ms = None if gap_a is None or not gap_a.fresh else float(gap_a.value) * 1000.0
    behind_ms = None if gap_b is None or not gap_b.fresh else float(gap_b.value) * 1000.0
    pos = facts.position
    position = None if pos is None or not pos.fresh else pos.value
    try:
        lap_n = int(_lap_number(facts) or 0)
    except (TypeError, ValueError):
        lap_n = 0
    return update_battle(
        {},
        lap=lap_n,
        position=position,
        gap_ahead_ms=ahead_ms,
        gap_behind_ms=behind_ms,
    )


def _fact_float(fact: Optional[Fact]) -> Optional[float]:
    if fact is None or not fact.fresh:
        return None
    try:
        return float(fact.value)
    except (TypeError, ValueError):
        return None


def note_policy_spoken(dialogue: Dialogue, utterance: Utterance, *, values: dict[str, Any]) -> None:
    """Record fact values tied to a proactive line (for tests and orchestration)."""
    facts = tuple(SpokenFact(name=k, value=values[k]) for k in utterance.facts_used if k in values)
    dialogue.note_spoken(utterance.topic, facts=facts, text=utterance.text)


def _already_spoken(dialogue: Dialogue, utterance: Utterance) -> bool:
    topic = utterance.topic
    if not topic:
        return False
    if not utterance.facts_used:
        return any(item.topic == topic for item in dialogue.recent_spoken)
    for name in utterance.facts_used:
        if dialogue.spoken_value(topic, name) is not None:
            return True
    return False


def _fuel_surplus_respeak_allowed(dialogue: Dialogue, facts: RaceFacts) -> bool:
    """Re-alert fuel once if surplus worsens by >= 0.5 lap or turns negative."""
    spoken_raw = dialogue.spoken_value(_TOPIC_FUEL, "fuel_surplus_laps")
    if spoken_raw is None:
        return True
    try:
        spoken = float(spoken_raw)
    except (TypeError, ValueError):
        return True
    nf = _fact_float(facts.fuel_surplus_laps)
    if nf is None:
        return False
    if nf < 0 and spoken >= 0:
        return True
    if spoken - nf >= 0.5:
        return True
    return False


def _make_utterance(
    text: str,
    *,
    topic: str,
    facts: RaceFacts,
    priority: int,
    audio: str,
    facts_used: tuple[str, ...],
    logical_state: str = "",
) -> Utterance:
    return Utterance(
        text=text,
        priority=priority,
        audio=audio,
        facts_used=facts_used,
        topic=topic,
        logical_key=make_logical_key(
            session_uid=facts.session_uid,
            lap=_lap_number(facts),
            topic=topic,
            action=logical_state,
            text=text,
        ),
    )


def _sc_text(label: str) -> str:
    if label in _SC_END_LABELS:
        return "Track clear. Green flag."
    return {
        "safety_car": "Safety car.",
        "sc": "Safety car.",
        "vsc": "Virtual safety car.",
        "virtual_safety_car": "Virtual safety car.",
        "red_flag": "Red flag.",
        "red": "Red flag.",
    }.get(label, "Race control.")


def _previous_sc_label(previous: Optional[RaceFacts]) -> Optional[str]:
    if previous is None:
        return None
    sc = previous.fact("safety_car")
    if sc is None or not sc.fresh:
        return None
    return str(sc.value or "").lower()


def _critical_lines(
    previous: Optional[RaceFacts],
    facts: RaceFacts,
    dialogue: Dialogue,
) -> list[Utterance]:
    sc = facts.fact("safety_car")
    if sc is None or not sc.fresh:
        return []
    label = str(sc.value or "").lower()
    if label not in _SC_LABELS:
        return []
    prev_label = _previous_sc_label(previous)
    if label == prev_label:
        return []
    prior = dialogue.spoken_value(_TOPIC_SC, "safety_car")
    if prior == label:
        return []
    transition = f"{prev_label or 'none'}->{label}"
    return [
        _make_utterance(
            _sc_text(label),
            topic=_TOPIC_SC,
            facts=facts,
            priority=PRIORITY_CRITICAL,
            audio=AUDIO_RECORDED,
            facts_used=("safety_car",),
            logical_state=transition,
        )
    ]


def _pit_window_change(prev: RaceFacts, facts: RaceFacts, dialogue: Dialogue) -> Optional[Utterance]:
    if not facts.decision_fresh or not prev.decision_fresh:
        return None
    pw = facts.pit_window
    opw = prev.pit_window
    if not isinstance(pw, dict) or not isinstance(opw, dict):
        return None
    band = (pw.get("first_lap"), pw.get("last_lap"))
    oband = (opw.get("first_lap"), opw.get("last_lap"))
    if band == oband or band[0] is None or band[1] is None:
        return None
    text = f"Pit window is laps {band[0]} to {band[1]}."
    return _make_utterance(
        text,
        topic=_TOPIC_WINDOW,
        facts=facts,
        priority=PRIORITY_COMMENTARY,
        audio=AUDIO_DYNAMIC,
        facts_used=("pit_window",),
    )


def _gap_cross(prev_gap: Optional[float], now_gap: Optional[float]) -> bool:
    if prev_gap is None or now_gap is None:
        return False
    return prev_gap >= GAP_REPORT_FAR_S and now_gap <= GAP_REPORT_NEAR_S


def _obvious_gap_narration(gap_s: Optional[float], battle: dict[str, Any], *, ahead: bool) -> bool:
    if gap_s is None:
        return bool(battle.get("ahead" if ahead else "behind"))
    ms = gap_s * 1000.0
    code = "attack" if ahead else "behind_gain"
    other = None if ahead else ms
    front = ms if ahead else None
    return obvious_battle(code, front, other, battle)


def _gap_ahead_crossing(
    prev: RaceFacts,
    facts: RaceFacts,
    dialogue: Dialogue,
    battle: dict[str, Any],
) -> Optional[Utterance]:
    p = _fact_float(prev.gap_ahead_s)
    n = _fact_float(facts.gap_ahead_s)
    if not _gap_cross(p, n):
        return None
    if n is not None and n * 1000.0 <= BATTLE_ENTER_MS:
        return None
    if _obvious_gap_narration(n, battle, ahead=True):
        if p is not None and abs(p - n) < 0.5:
            return None
    text = f"Gap ahead is {n:.1f} seconds."
    return _make_utterance(
        text,
        topic=_GAP_TOPIC_AHEAD,
        facts=facts,
        priority=PRIORITY_COMMENTARY,
        audio=AUDIO_DYNAMIC,
        facts_used=("gap_ahead_s",),
        logical_state=f"gap_ahead:{n}",
    )


def _gap_behind_crossing(
    prev: RaceFacts,
    facts: RaceFacts,
    dialogue: Dialogue,
    battle: dict[str, Any],
) -> Optional[Utterance]:
    p = _fact_float(prev.gap_behind_s)
    n = _fact_float(facts.gap_behind_s)
    if not _gap_cross(p, n):
        return None
    if n is not None and n * 1000.0 <= BATTLE_ENTER_MS:
        return None
    if _obvious_gap_narration(n, battle, ahead=False):
        if p is not None and abs(p - n) < 0.5:
            return None
    text = f"Car behind is {n:.1f} seconds."
    return _make_utterance(
        text,
        topic=_GAP_TOPIC_BEHIND,
        facts=facts,
        priority=PRIORITY_COMMENTARY,
        audio=AUDIO_DYNAMIC,
        facts_used=("gap_behind_s",),
        logical_state=f"gap_behind:{n}",
    )


def _pace_behind_jump(
    prev: RaceFacts,
    facts: RaceFacts,
    dialogue: Dialogue,
    battle: dict[str, Any],
) -> Optional[Utterance]:
    behind = facts.car_behind
    if behind is None or not behind.fresh:
        return None
    pace = behind.pace_delta_per_lap_ms
    if pace is None or not pace.fresh:
        return None
    try:
        delta = float(pace.value)
    except (TypeError, ValueError):
        return None
    if delta <= 0:
        return None
    prev_behind = prev.car_behind
    prev_pace = None if prev_behind is None else prev_behind.pace_delta_per_lap_ms
    if prev_pace is not None and prev_pace.fresh:
        try:
            if abs(delta - float(prev_pace.value)) < PACE_JUMP_MS:
                return None
        except (TypeError, ValueError):
            pass
    gb = _fact_float(facts.gap_behind_s)
    if gb is not None and gb * 1000.0 <= BATTLE_ENTER_MS:
        return None
    tenths = min(50.0, max(0.0, float(delta) / 100.0))
    if tenths < 0.5:
        return None
    unit = "tenth" if abs(tenths - 1.0) < 0.05 else "tenths"
    text = f"Car behind is gaining about {tenths:.1f} {unit} a lap."
    return _make_utterance(
        text,
        topic=_TOPIC_PACE_BEHIND,
        facts=facts,
        priority=PRIORITY_COMMENTARY,
        audio=AUDIO_DYNAMIC,
        facts_used=("car_behind",),
    )


def _wear_slope(prev: RaceFacts, facts: RaceFacts, dialogue: Dialogue) -> Optional[Utterance]:
    w = _fact_float(facts.tyre_wear)
    pw = _fact_float(prev.tyre_wear)
    if w is None or w < WEAR_HIGH_PCT:
        return None
    if pw is not None and w - pw < 5.0:
        return None
    text = f"Tyre wear is high at {w:.0f} percent."
    return _make_utterance(
        text,
        topic=_TOPIC_WEAR,
        facts=facts,
        priority=PRIORITY_COMMENTARY,
        audio=AUDIO_DYNAMIC,
        facts_used=("tyre_wear",),
    )


def _fuel_threshold(prev: RaceFacts, facts: RaceFacts, dialogue: Dialogue) -> Optional[Utterance]:
    pf = _fact_float(prev.fuel_surplus_laps)
    nf = _fact_float(facts.fuel_surplus_laps)
    if nf is None or nf == 0 or nf > FUEL_LOW_LAPS:
        return None
    if pf is not None and pf <= FUEL_LOW_LAPS and nf >= pf:
        return None
    if nf < 0:
        text = f"Fuel is tight, short by {abs(nf):.1f} laps on the distance."
    else:
        text = f"Fuel is tight, only plus {nf:.1f} laps over the distance."
    return _make_utterance(
        text,
        topic=_TOPIC_FUEL,
        facts=facts,
        priority=PRIORITY_COMMENTARY,
        audio=AUDIO_DYNAMIC,
        facts_used=("fuel_surplus_laps",),
    )


def _ers_threshold(prev: RaceFacts, facts: RaceFacts, dialogue: Dialogue) -> Optional[Utterance]:
    pe = _fact_float(prev.ers_pct)
    ne = _fact_float(facts.ers_pct)
    if ne is None or ne > ERS_LOW_PCT:
        return None
    if pe is not None and pe <= ERS_LOW_PCT:
        return None
    text = f"ERS is down to {ne:.0f} percent."
    return _make_utterance(
        text,
        topic=_TOPIC_ERS,
        facts=facts,
        priority=PRIORITY_COMMENTARY,
        audio=AUDIO_DYNAMIC,
        facts_used=("ers_pct",),
    )


def _new_damage(prev: RaceFacts, facts: RaceFacts, dialogue: Dialogue) -> Optional[Utterance]:
    dmg = facts.damage
    pd = prev.damage
    if dmg is None or not dmg.fresh:
        return None
    if str(dmg.value) in {"", "0", "none", "None"}:
        return None
    if pd is not None and pd.fresh and str(pd.value) == str(dmg.value):
        return None
    raw = dmg.value
    if isinstance(raw, dict):
        wings = []
        try:
            fw = raw.get("front_wing_damage")
            if fw not in (None, 0):
                wings.append(f"front wing {int(fw)} percent")
        except (TypeError, ValueError):
            pass
        try:
            rw = raw.get("rear_wing_damage")
            if rw not in (None, 0):
                wings.append(f"rear wing {int(rw)} percent")
        except (TypeError, ValueError):
            pass
        text = "Damage reported: " + ", ".join(wings) + "." if wings else "Damage reported."
    else:
        text = f"Damage reported: {raw}."
    return _make_utterance(
        text,
        topic=_TOPIC_DAMAGE,
        facts=facts,
        priority=PRIORITY_COMMENTARY,
        audio=AUDIO_DYNAMIC,
        facts_used=("damage",),
    )


def _new_penalty(prev: RaceFacts, facts: RaceFacts, dialogue: Dialogue) -> Optional[Utterance]:
    pen = facts.penalties
    pp = prev.penalties
    if pen is None or not pen.fresh:
        return None
    try:
        count = int(pen.value)
    except (TypeError, ValueError):
        return None
    if count <= 0:
        return None
    if pp is not None and pp.fresh:
        try:
            if int(pp.value) >= count:
                return None
        except (TypeError, ValueError):
            pass
    text = f"Penalty on board. {count} seconds."
    return _make_utterance(
        text,
        topic=_TOPIC_PENALTY,
        facts=facts,
        priority=PRIORITY_CRITICAL,
        audio=AUDIO_RECORDED,
        facts_used=("penalties",),
        logical_state=f"penalty:{count}",
    )


def _mandatory_stop(prev: RaceFacts, facts: RaceFacts, dialogue: Dialogue) -> Optional[Utterance]:
    if not facts.decision_fresh:
        return None
    reason = str(facts.call_reason or facts.reason or "").lower()
    if "mandatory" not in reason:
        return None
    if prev.decision_fresh and str(prev.call_reason or "").lower().find("mandatory") >= 0:
        return None
    text = "Mandatory stop. Box this lap."
    return _make_utterance(
        text,
        topic=_TOPIC_MANDATORY,
        facts=facts,
        priority=PRIORITY_CRITICAL,
        audio=AUDIO_RECORDED,
        facts_used=("call_reason", "action"),
    )