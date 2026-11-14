"""Build a timestamped race snapshot from facts that are already known.

The builder reads telemetry, the Phase 5 brief, and recent radio text. It
does not call the strategy simulator, the decision engine, or a shadow
model. A missing measurement stays ``None`` with a reason. A stale
measurement keeps its value and is marked not fresh, so the answer layer
can refuse to quote it as current.

Phase 8 input is reduced to a fixed note that it is shadow-only. The shadow
recommendation is not copied into the snapshot. Phase 10 input is reduced
to a fixed note that it is non-operational. Neither note is a pit call.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Sequence

from telemetry.engineer_v2.facts import Fact, missing, reading
from telemetry.engineer_v2.names import (
    LIFECYCLE_PHASES,
    PIT_CALLS,
    SAFETY_CAR_STATUS,
    SESSION_TYPE_NAMES,
    compound_label,
)
from telemetry.weather_snapshot import WEATHER_NAMES

UDP_STALE_S = 5.0
DECISION_STALE_S = 180.0
SYNTHETIC_SOURCE = "synthetic_fixture"
LIVE_SOURCE = "live_udp"
BRIEF_SOURCE = "phase5_brief"

FACT_NAMES = (
    "session_uid",
    "session_phase",
    "session_type",
    "track_name",
    "lap",
    "completed_lap",
    "total_laps",
    "position",
    "gap_ahead_ms",
    "gap_ahead_s",
    "gap_ahead_name",
    "gap_behind_ms",
    "gap_behind_s",
    "gap_behind_name",
    "tyre_compound",
    "tyre_age_laps",
    "tyre_wear_pct",
    "fuel_margin_laps",
    "fuel_remaining_laps",
    "ers_store_pct",
    "damage",
    "weather",
    "rain_percentage",
    "track_status",
    "pit_window",
    "phase5_decision",
    "phase5_reason",
    "recent_radio",
    "phase8_note",
    "phase10_note",
)


@dataclass(frozen=True)
class RaceSnapshot:
    captured_utc: str
    origin: str
    synthetic: bool
    label: str
    session_uid: Fact
    session_phase: Fact
    session_type: Fact
    track_name: Fact
    lap: Fact
    completed_lap: Fact
    total_laps: Fact
    position: Fact
    gap_ahead_ms: Fact
    gap_ahead_s: Fact
    gap_ahead_name: Fact
    gap_behind_ms: Fact
    gap_behind_s: Fact
    gap_behind_name: Fact
    tyre_compound: Fact
    tyre_age_laps: Fact
    tyre_wear_pct: Fact
    fuel_margin_laps: Fact
    fuel_remaining_laps: Fact
    ers_store_pct: Fact
    damage: Fact
    weather: Fact
    rain_percentage: Fact
    track_status: Fact
    pit_window: Fact
    phase5_decision: Fact
    phase5_reason: Fact
    recent_radio: Fact
    phase8_note: Fact
    phase10_note: Fact

    @property
    def authority(self) -> str:
        return "phase5"

    @property
    def pit_call_issued(self) -> bool:
        return False

    def facts(self) -> dict[str, Fact]:
        return {name: getattr(self, name) for name in FACT_NAMES}

    def public(self) -> dict[str, Any]:
        return {
            "captured_utc": self.captured_utc,
            "origin": self.origin,
            "synthetic": self.synthetic,
            "label": self.label,
            "authority": self.authority,
            "pit_call_issued": False,
            "facts": {name: fact.public() for name, fact in self.facts().items()},
        }


def build_from_live(
    telemetry: Optional[Mapping[str, Any]] = None,
    brief: Optional[Mapping[str, Any]] = None,
    radio: Optional[Any] = None,
    *,
    now: Optional[datetime] = None,
    shadow: Optional[Mapping[str, Any]] = None,
    prerace: Optional[Mapping[str, Any]] = None,
    udp_stale_s: float = UDP_STALE_S,
    decision_stale_s: float = DECISION_STALE_S,
) -> RaceSnapshot:
    """Read the live snapshot and the current Phase 5 brief. No writes."""
    tel = dict(telemetry or {})
    brief_map = dict(brief or {})
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    captured = _iso(moment)
    live = _session_live(tel)
    session_time = _num(tel.get("session_time"))
    clock = session_time if live else None

    uid = _uid(tel.get("session_uid"))
    if uid is None:
        uid = _uid(brief_map.get("session_uid"))
    session_uid = (
        reading(uid, LIVE_SOURCE if _session_live(tel) else BRIEF_SOURCE, observed_utc=captured)
        if uid is not None
        else missing("no_live_session")
    )

    lifecycle = tel.get("session_lifecycle") if isinstance(tel.get("session_lifecycle"), dict) else {}
    phase = str(lifecycle.get("phase") or "")
    session_phase = (
        reading(phase, LIVE_SOURCE, observed_utc=captured)
        if phase in LIFECYCLE_PHASES
        else missing("not_reported")
    )

    session = tel.get("session") if isinstance(tel.get("session"), dict) else {}
    session_type = _session_type(session, live, captured)
    track_name = _track_name(session, live, captured)
    lap = _live_lap_fact(tel, live, clock, captured)
    total_laps = _total_laps(session, brief_map, live, captured)

    progress_age = _stamp_age(clock, _num(tel.get("cars_progress_session_time")))
    progress_fresh = progress_age is not None and 0 <= progress_age <= udp_stale_s
    progress_reason = _age_reason(progress_age, udp_stale_s, present=_has_progress(tel))
    player, names = _player_and_names(tel)
    position, ahead, behind = _gaps(
        player,
        tel,
        names,
        progress_fresh=progress_fresh,
        progress_reason=progress_reason,
        progress_age=progress_age,
        observed_utc=captured,
    )

    tyres = tel.get("tyre_data") if isinstance(tel.get("tyre_data"), dict) else {}
    tyre_age_s = _stamp_age(clock, _num(tyres.get("timestamp")))
    tyre_fresh = tyre_age_s is not None and 0 <= tyre_age_s <= udp_stale_s
    tyre_reason = _age_reason(tyre_age_s, udp_stale_s, present=bool(tyres))
    compound, age, wear = _tyres(tyres, tyre_fresh, tyre_reason, tyre_age_s, captured)

    decision, reason, window, completed, margin, decision_fresh = _phase5(
        brief_map,
        tel,
        moment,
        decision_stale_s,
    )
    fuel_remaining = _fuel_remaining(tel, live, clock, captured)
    damage = _damage(tel, live, clock, udp_stale_s, captured)
    ers = _ers(tel, live, captured)
    weather, rain = _weather(tel, live, captured)
    track = _track(tel, brief_map, live, decision_fresh, captured)
    radio_fact = _radio(radio, moment, captured)

    phase8 = (
        reading("shadow_only_not_a_pit_call", "phase8_shadow", fresh=True, observed_utc=captured)
        if isinstance(shadow, Mapping)
        else missing("not_supplied", source="phase8_shadow")
    )
    phase10 = (
        reading("non_operational", "phase10", fresh=True, observed_utc=captured)
        if isinstance(prerace, Mapping)
        else missing("not_supplied", source="phase10")
    )

    return _assemble(
        captured_utc=captured,
        origin="live",
        synthetic=False,
        label="Live telemetry and the current Phase 5 brief. Read only.",
        session_uid=session_uid,
        session_phase=session_phase,
        session_type=session_type,
        track_name=track_name,
        lap=lap,
        completed_lap=completed,
        total_laps=total_laps,
        position=position,
        gap_ahead_ms=ahead[0],
        gap_ahead_s=ahead[1],
        gap_ahead_name=ahead[2],
        gap_behind_ms=behind[0],
        gap_behind_s=behind[1],
        gap_behind_name=behind[2],
        tyre_compound=compound,
        tyre_age_laps=age,
        tyre_wear_pct=wear,
        fuel_margin_laps=margin,
        fuel_remaining_laps=fuel_remaining,
        ers_store_pct=ers,
        damage=damage,
        weather=weather,
        rain_percentage=rain,
        track_status=track,
        pit_window=window,
        phase5_decision=decision,
        phase5_reason=reason,
        recent_radio=radio_fact,
        phase8_note=phase8,
        phase10_note=phase10,
    )


def build_from_fixture_lap(
    lap: Mapping[str, Any],
    *,
    label: str,
    captured_utc: Optional[str] = None,
) -> RaceSnapshot:
    """One scripted lap. Values are copied. Omitted keys stay missing.

    ``label`` must say the lap is synthetic. This function does not invent a
    Phase 5 call: ``phase5_decision`` is copied only when the fixture names
    BOX or STAY_OUT.
    """
    if "synthetic" not in label.lower():
        raise ValueError("synthetic fixtures must be labelled synthetic")
    moment = captured_utc or str(lap.get("captured_utc") or "")
    if not moment:
        moment = "1970-01-01T00:00:00+00:00"
    source = SYNTHETIC_SOURCE

    def take(key: str, *, kind: str = "any") -> Fact:
        if key not in lap or lap.get(key) is None:
            return missing("not_in_fixture", source=source)
        value = lap.get(key)
        coerced = _coerce(kind, value)
        if coerced is None:
            return missing("unusable_fixture_value", source=source)
        return reading(coerced, source, fresh=True, observed_utc=moment)

    decision_raw = lap.get("phase5_decision")
    if decision_raw is None:
        decision = missing("not_in_fixture", source=source)
    elif str(decision_raw) not in PIT_CALLS:
        decision = missing("phase5_decision_unrecognised", source=source)
    else:
        decision = reading(str(decision_raw), source, fresh=True, observed_utc=moment)

    ahead_ms = take("gap_ahead_ms", kind="int")
    behind_ms = take("gap_behind_ms", kind="int")
    return _assemble(
        captured_utc=moment,
        origin="synthetic",
        synthetic=True,
        label=label,
        session_uid=take("session_uid", kind="str"),
        session_phase=_phase_fact(lap.get("session_phase"), source, moment),
        session_type=take("session_type", kind="str"),
        track_name=take("track_name", kind="str"),
        lap=take("lap", kind="int"),
        completed_lap=take("completed_lap", kind="int"),
        total_laps=take("total_laps", kind="int"),
        position=take("position", kind="int"),
        gap_ahead_ms=ahead_ms,
        gap_ahead_s=_seconds_from_ms(ahead_ms),
        gap_ahead_name=take("gap_ahead_name", kind="str"),
        gap_behind_ms=behind_ms,
        gap_behind_s=_seconds_from_ms(behind_ms),
        gap_behind_name=take("gap_behind_name", kind="str"),
        tyre_compound=take("tyre_compound", kind="str"),
        tyre_age_laps=take("tyre_age_laps", kind="int"),
        tyre_wear_pct=take("tyre_wear_pct", kind="number"),
        fuel_margin_laps=take("fuel_margin_laps", kind="number"),
        fuel_remaining_laps=take("fuel_remaining_laps", kind="number"),
        ers_store_pct=take("ers_store_pct", kind="number"),
        damage=_damage_fact(lap.get("damage"), source, moment, missing_reason="not_in_fixture"),
        weather=take("weather", kind="str"),
        rain_percentage=take("rain_percentage", kind="int"),
        track_status=_track_fact(lap.get("track_status"), source, moment),
        pit_window=_window_fact(lap.get("pit_window"), source, moment, fresh=True, age_s=None),
        phase5_decision=decision,
        phase5_reason=take("phase5_reason", kind="str"),
        recent_radio=_radio_fact_from_list(lap.get("recent_radio"), source, moment, fresh=True),
        phase8_note=reading("shadow_only_not_a_pit_call", "phase8_shadow", fresh=True, observed_utc=moment)
        if lap.get("phase8_present")
        else missing("not_supplied", source="phase8_shadow"),
        phase10_note=reading("non_operational", "phase10", fresh=True, observed_utc=moment)
        if lap.get("phase10_present")
        else missing("not_supplied", source="phase10"),
    )


def exact_tenth_seconds(ms: int) -> Optional[float]:
    """Seconds, only when the millisecond value is an exact tenth."""
    if ms <= 0 or ms % 100 != 0:
        return None
    return ms / 1000.0


def _assemble(**fields: Any) -> RaceSnapshot:
    return RaceSnapshot(**fields)


def _seconds_from_ms(ms_fact: Fact) -> Fact:
    if not isinstance(ms_fact.value, int):
        return missing(ms_fact.reason or "not_reported", source=ms_fact.source)
    seconds = exact_tenth_seconds(ms_fact.value)
    if seconds is None:
        return missing("not_an_exact_tenth", source="derived_from_gap_ms")
    return reading(
        seconds,
        "derived_from_gap_ms",
        fresh=ms_fact.fresh,
        reason=None if ms_fact.fresh else (ms_fact.reason or "stale"),
        age_s=ms_fact.age_s,
        observed_utc=ms_fact.observed_utc,
    )


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _num(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return number


def _int(value: Any) -> Optional[int]:
    number = _num(value)
    if number is None:
        return None
    return int(number)


def _uid(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        text = str(value).strip()
        return text or None
    if number == 0:
        return None
    return str(number)


def _session_live(tel: Mapping[str, Any]) -> bool:
    return _uid(tel.get("session_uid")) is not None


def _parse_utc(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace(" UTC", "+00:00").replace("Z", "+00:00")
    if "T" not in text and " " in text:
        text = text.replace(" ", "T", 1)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _stamp_age(session_time: Optional[float], stamp: Optional[float]) -> Optional[float]:
    if session_time is None or stamp is None:
        return None
    return session_time - stamp


def _age_reason(age: Optional[float], limit: float, *, present: bool) -> str:
    if not present:
        return "not_reported"
    if age is None:
        return "no_packet_timestamp"
    if age < 0 or age > limit:
        return "stale"
    return "ok"


def _session_type(session: Mapping[str, Any], live: bool, captured: str) -> Fact:
    if not live or "session_type" not in session:
        return missing("not_reported")
    name = SESSION_TYPE_NAMES.get(_int(session.get("session_type")) or -1)
    if name is None or name == "Unknown":
        return missing("unrecognised_session_type")
    return reading(name, LIVE_SOURCE, observed_utc=captured)


def _track_name(session: Mapping[str, Any], live: bool, captured: str) -> Fact:
    if not live:
        return missing("no_live_session")
    name = " ".join(str(session.get("track_name") or "").split())
    if not name or name.lower() == "unknown":
        return missing("not_reported")
    return reading(name, LIVE_SOURCE, observed_utc=captured)


def _live_lap_fact(
    tel: Mapping[str, Any],
    live: bool,
    clock: Optional[float],
    captured: str,
) -> Fact:
    if not live:
        return missing("no_live_session")
    lap_block = tel.get("lap") if isinstance(tel.get("lap"), dict) else {}
    race = tel.get("race_state") if isinstance(tel.get("race_state"), dict) else {}
    number = None
    for value in (lap_block.get("current_lap_num"), race.get("lap_number")):
        parsed = _int(value)
        if parsed is not None and parsed >= 1:
            number = parsed
            break
    if number is None:
        return missing("not_reported")
    age = _stamp_age(clock, clock)
    fresh = clock is not None
    return reading(
        number,
        LIVE_SOURCE,
        fresh=fresh,
        reason=None if fresh else "no_packet_timestamp",
        age_s=0.0 if fresh else None,
        observed_utc=captured,
    )


def _total_laps(session: Mapping[str, Any], brief: Mapping[str, Any], live: bool, captured: str) -> Fact:
    number = _int(session.get("total_laps")) if live else None
    if number is not None and number >= 1:
        return reading(number, LIVE_SOURCE, observed_utc=captured)
    strategy = brief.get("strategy") if isinstance(brief.get("strategy"), dict) else {}
    number = _int(strategy.get("total_laps")) or _int(brief.get("total_laps"))
    if number is not None and number >= 1:
        return reading(number, BRIEF_SOURCE, observed_utc=captured)
    return missing("not_reported")


def _has_progress(tel: Mapping[str, Any]) -> bool:
    rows = tel.get("cars_progress")
    return isinstance(rows, list) and any(isinstance(row, dict) for row in rows)


def _player_and_names(tel: Mapping[str, Any]) -> tuple[dict[str, Any], dict[int, str]]:
    index = _int(tel.get("player_car_index"))
    rows = tel.get("cars_progress") if isinstance(tel.get("cars_progress"), list) else []
    player: dict[str, Any] = {}
    if index is not None:
        for row in rows:
            if isinstance(row, dict) and _int(row.get("index")) == index:
                player = row
                break
    names: dict[int, str] = {}
    participants = tel.get("participants") if isinstance(tel.get("participants"), list) else []
    for row in participants:
        if not isinstance(row, dict):
            continue
        idx = _int(row.get("vehicle_idx", row.get("index")))
        name = " ".join(str(row.get("name") or "").split())
        if idx is None or not name or name.lower() == "player":
            continue
        names[idx] = name
    return player, names


def _gaps(
    player: Mapping[str, Any],
    tel: Mapping[str, Any],
    names: Mapping[int, str],
    *,
    progress_fresh: bool,
    progress_reason: str,
    progress_age: Optional[float],
    observed_utc: str,
) -> tuple[Fact, tuple[Fact, Fact, Fact], tuple[Fact, Fact, Fact]]:
    if not player:
        missing_pos = missing("not_reported")
        return missing_pos, _empty_gap("not_reported"), _empty_gap("not_reported")
    position_source = str(player.get("position_source") or "")
    position_number = _int(player.get("position"))
    if position_source != "observed_udp" or position_number is None or position_number < 1:
        return missing("not_observed"), _empty_gap("not_observed"), _empty_gap("not_observed")
    if not progress_fresh:
        stale = reading(
            position_number,
            LIVE_SOURCE,
            fresh=False,
            reason=progress_reason,
            age_s=progress_age,
            observed_utc=observed_utc,
        )
        ahead = _as_stale(
            _one_gap(
                role="ahead",
                player=player,
                position=position_number,
                rows=tel.get("cars_progress") if isinstance(tel.get("cars_progress"), list) else [],
                names=names,
                player_lap=_int(player.get("current_lap_num")),
                age_s=progress_age,
                observed_utc=observed_utc,
            ),
            progress_reason,
            progress_age,
        )
        behind = _as_stale(
            _one_gap(
                role="behind",
                player=player,
                position=position_number,
                rows=tel.get("cars_progress") if isinstance(tel.get("cars_progress"), list) else [],
                names=names,
                player_lap=_int(player.get("current_lap_num")),
                age_s=progress_age,
                observed_utc=observed_utc,
            ),
            progress_reason,
            progress_age,
        )
        return stale, ahead, behind

    position = reading(position_number, LIVE_SOURCE, age_s=progress_age, observed_utc=observed_utc)
    ahead = _one_gap(
        role="ahead",
        player=player,
        position=position_number,
        rows=tel.get("cars_progress") if isinstance(tel.get("cars_progress"), list) else [],
        names=names,
        player_lap=_int(player.get("current_lap_num")),
        age_s=progress_age,
        observed_utc=observed_utc,
    )
    behind = _one_gap(
        role="behind",
        player=player,
        position=position_number,
        rows=tel.get("cars_progress") if isinstance(tel.get("cars_progress"), list) else [],
        names=names,
        player_lap=_int(player.get("current_lap_num")),
        age_s=progress_age,
        observed_utc=observed_utc,
    )
    return position, ahead, behind


def _empty_gap(reason: str) -> tuple[Fact, Fact, Fact]:
    return missing(reason), missing(reason), missing(reason)


def _as_stale(
    gaps: tuple[Fact, Fact, Fact],
    reason: str,
    age: Optional[float],
) -> tuple[Fact, Fact, Fact]:
    marked = []
    for fact in gaps:
        if fact.value is None and fact.reason not in (None, "ok"):
            marked.append(reading(None, fact.source, fresh=False, reason=fact.reason, age_s=age, observed_utc=fact.observed_utc))
        else:
            marked.append(
                reading(
                    fact.value,
                    fact.source,
                    fresh=False,
                    reason=reason,
                    age_s=age,
                    observed_utc=fact.observed_utc,
                )
            )
    return marked[0], marked[1], marked[2]


def _one_gap(
    *,
    role: str,
    player: Mapping[str, Any],
    position: int,
    rows: Sequence[Any],
    names: Mapping[int, str],
    player_lap: Optional[int],
    age_s: Optional[float],
    observed_utc: str,
) -> tuple[Fact, Fact, Fact]:
    if role == "ahead" and position == 1:
        leading = reading(None, LIVE_SOURCE, fresh=True, reason="leading", age_s=age_s, observed_utc=observed_utc)
        return leading, missing("leading"), missing("leading")
    if role == "ahead":
        ms = _int(player.get("delta_to_car_in_front_ms"))
        source = str(player.get("delta_source") or "")
        if source != "observed_udp" or ms is None or ms <= 0:
            return _empty_gap("not_observed")
        return _measured_gap(ms, None, age_s, observed_utc)
    target = position + 1
    found = [row for row in rows if isinstance(row, dict) and _int(row.get("position")) == target]
    if len(found) != 1:
        return _empty_gap("not_observed")
    car = found[0]
    car_lap = _int(car.get("current_lap_num"))
    if player_lap is not None and car_lap is not None and car_lap != player_lap:
        return _empty_gap("different_lap")
    source = str(car.get("gap_source") or car.get("delta_source") or "")
    ms = _int(car.get("delta_to_car_in_front_ms"))
    if source != "observed_udp" or ms is None or ms <= 0 or car.get("gap_usable") is False:
        return _empty_gap("not_observed")
    name = names.get(_int(car.get("index")) or -1)
    return _measured_gap(ms, name, age_s, observed_utc)


def _measured_gap(
    ms: int,
    name: Optional[str],
    age_s: Optional[float],
    observed_utc: str,
) -> tuple[Fact, Fact, Fact]:
    ms_fact = reading(ms, LIVE_SOURCE, age_s=age_s, observed_utc=observed_utc)
    name_fact = (
        reading(name, LIVE_SOURCE, age_s=age_s, observed_utc=observed_utc)
        if name
        else missing("name_not_in_packet")
    )
    return ms_fact, _seconds_from_ms(ms_fact), name_fact


def _tyres(
    tyres: Mapping[str, Any],
    fresh: bool,
    reason: str,
    age_s: Optional[float],
    captured: str,
) -> tuple[Fact, Fact, Fact]:
    if not tyres:
        return missing("not_reported"), missing("not_reported"), missing("not_reported")
    label = compound_label(tyres.get("tyre_compound_visual"), tyres.get("tyre_compound_actual"))
    if label is None and (tyres.get("tyre_compound_visual") not in (None, 0, "") or tyres.get("tyre_compound_actual") not in (None, 0, "")):
        compound = missing("unrecognised_compound")
    elif label is None:
        compound = missing("not_reported")
    else:
        compound = reading(
            label,
            LIVE_SOURCE,
            fresh=fresh,
            reason=None if fresh else reason,
            age_s=age_s,
            observed_utc=captured,
        )
    age_laps = _int(tyres.get("tyre_age_laps"))
    age = (
        reading(age_laps, LIVE_SOURCE, fresh=fresh, reason=None if fresh else reason, age_s=age_s, observed_utc=captured)
        if age_laps is not None and age_laps >= 0
        else missing("not_reported")
    )
    wears = []
    for key in ("tyre_wear_fl", "tyre_wear_fr", "tyre_wear_rl", "tyre_wear_rr"):
        if key not in tyres or tyres.get(key) is None:
            continue
        number = _num(tyres.get(key))
        if number is not None:
            wears.append(number)
    if not wears:
        wear = missing("not_reported")
    else:
        mean = sum(wears) / len(wears)
        shown: Any = int(mean) if abs(mean - round(mean)) < 1e-9 else round(mean, 1)
        wear = reading(
            shown,
            LIVE_SOURCE,
            fresh=fresh,
            reason=None if fresh else (reason if len(wears) == 4 else "partial_corners"),
            age_s=age_s,
            observed_utc=captured,
        )
        if fresh and len(wears) < 4:
            wear = reading(shown, LIVE_SOURCE, fresh=True, reason="partial_corners", age_s=age_s, observed_utc=captured)
    return compound, age, wear


def _phase5(
    brief: Mapping[str, Any],
    tel: Mapping[str, Any],
    now: datetime,
    stale_s: float,
) -> tuple[Fact, Fact, Fact, Fact, Fact, bool]:
    action = str(brief.get("action") or "")
    strategy = brief.get("strategy") if isinstance(brief.get("strategy"), dict) else {}
    call = str(strategy.get("call") or "")
    updated = _parse_utc(brief.get("updated_utc"))
    age = None if updated is None else (now - updated).total_seconds()
    live = _int((tel.get("lap") or {}).get("current_lap_num") if isinstance(tel.get("lap"), dict) else None)
    brief_live = _int(brief.get("live_lap"))
    lap_moved = live is not None and brief_live is not None and live > brief_live
    fresh = updated is not None and age is not None and 0 <= age <= stale_s and not lap_moved
    if action and call and action in PIT_CALLS and call in PIT_CALLS and action != call:
        decision = missing("phase5_action_and_call_disagree", source=BRIEF_SOURCE)
        fresh = False
    elif action not in PIT_CALLS:
        decision = missing("phase5_not_reported", source=BRIEF_SOURCE)
        fresh = False
    else:
        reason = "stale" if not fresh else None
        if updated is None:
            reason = "no_timestamp"
        elif lap_moved:
            reason = "stale"
        decision = reading(
            action,
            BRIEF_SOURCE,
            fresh=fresh,
            reason=reason,
            age_s=age,
            observed_utc=None if updated is None else _iso(updated),
        )
    text = str(brief.get("decision_reason") or "")
    phase_reason = (
        reading(text, BRIEF_SOURCE, fresh=decision.fresh, reason=decision.reason, age_s=decision.age_s, observed_utc=decision.observed_utc)
        if text
        else missing("not_reported", source=BRIEF_SOURCE)
    )
    window = _window_fact(
        strategy.get("pit_window") if strategy.get("available") else None,
        BRIEF_SOURCE,
        decision.observed_utc or "",
        fresh=bool(decision.fresh and strategy.get("available")),
        age_s=decision.age_s,
        stale_reason=decision.reason,
    )
    completed_number = _int(brief.get("lap"))
    completed = (
        reading(
            completed_number,
            BRIEF_SOURCE,
            fresh=decision.fresh,
            reason=decision.reason,
            age_s=decision.age_s,
            observed_utc=decision.observed_utc,
        )
        if completed_number is not None
        else missing("not_reported", source=BRIEF_SOURCE)
    )
    forecast = brief.get("forecast") if isinstance(brief.get("forecast"), dict) else {}
    margin_value = _num(forecast.get("fuel_margin_laps")) if forecast.get("available") else None
    if margin_value is None:
        margin = missing("not_reported", source=BRIEF_SOURCE)
    else:
        shown: Any = int(margin_value) if float(margin_value).is_integer() else round(margin_value, 1)
        margin = reading(
            shown,
            BRIEF_SOURCE,
            fresh=bool(decision.fresh and forecast.get("available")),
            reason=None if decision.fresh else (decision.reason or "stale"),
            age_s=decision.age_s,
            observed_utc=decision.observed_utc,
        )
    return decision, phase_reason, window, completed, margin, bool(decision.fresh)


def _fuel_remaining(tel: Mapping[str, Any], live: bool, clock: Optional[float], captured: str) -> Fact:
    if not live:
        return missing("no_live_session")
    fuel = tel.get("fuel") if isinstance(tel.get("fuel"), dict) else {}
    remaining = _num(fuel.get("remaining_laps"))
    in_tank = _num(fuel.get("in_tank"))
    capacity = _num(fuel.get("capacity"))
    if remaining is None:
        return missing("not_reported")
    if remaining <= 0 and (in_tank in (None, 0) or in_tank <= 0) and (capacity in (None, 0) or capacity <= 0):
        return missing("not_reported")
    if clock is None:
        return reading(remaining, LIVE_SOURCE, fresh=False, reason="no_packet_timestamp", observed_utc=captured)
    shown: Any = int(remaining) if float(remaining).is_integer() else round(remaining, 1)
    return reading(shown, LIVE_SOURCE, age_s=0.0, observed_utc=captured)


def _damage(
    tel: Mapping[str, Any],
    live: bool,
    clock: Optional[float],
    limit: float,
    captured: str,
) -> Fact:
    if not live:
        return missing("no_live_session")
    raw = tel.get("car_damage") if isinstance(tel.get("car_damage"), dict) else {}
    if not raw:
        return missing("not_reported")
    mapped = {}
    pairs = (
        ("front_wing", "front_wing_damage"),
        ("rear_wing", "rear_wing_damage"),
        ("engine", "engine_damage"),
        ("gearbox", "gearbox_damage"),
    )
    for name, key in pairs:
        if key in raw and raw.get(key) is not None:
            number = _int(raw.get(key))
            if number is not None:
                mapped[name] = number
    if "drs_fault" in raw and raw.get("drs_fault") is not None:
        mapped["drs"] = 1 if _int(raw.get("drs_fault")) else 0
    if not mapped:
        return missing("not_reported")
    age = _stamp_age(clock, _num(tel.get("cars_damage_session_time")))
    if tel.get("cars_damage_session_time") is None:
        fresh = clock is not None
        reason = None if fresh else "no_packet_timestamp"
        age_s = 0.0 if fresh else None
    else:
        fresh = age is not None and 0 <= age <= limit
        reason = None if fresh else "stale"
        age_s = age
    return reading(mapped, LIVE_SOURCE, fresh=fresh, reason=reason, age_s=age_s, observed_utc=captured)


def _ers(tel: Mapping[str, Any], live: bool, captured: str) -> Fact:
    if not live:
        return missing("no_live_session")
    battery = tel.get("battery") if isinstance(tel.get("battery"), dict) else {}
    if "ers_store_pct" not in battery:
        return missing("not_reported")
    pct = _num(battery.get("ers_store_pct"))
    energy = _num(battery.get("ers_store_energy")) or 0.0
    deployed = _num(battery.get("ers_deployed_this_lap")) or 0.0
    harvest = (_num(battery.get("ers_harvested_mguk")) or 0.0) + (_num(battery.get("ers_harvested_mguh")) or 0.0)
    if pct is None:
        return missing("not_reported")
    if pct <= 0 and energy <= 0 and deployed <= 0 and harvest <= 0:
        return missing("not_reported")
    shown: Any = int(pct) if float(pct).is_integer() else round(pct, 1)
    return reading(shown, LIVE_SOURCE, age_s=0.0, observed_utc=captured)


def _weather(tel: Mapping[str, Any], live: bool, captured: str) -> tuple[Fact, Fact]:
    if not live:
        return missing("no_live_session"), missing("no_live_session")
    session = tel.get("session") if isinstance(tel.get("session"), dict) else {}
    if "weather" not in session:
        weather = missing("not_reported")
    else:
        code = _int(session.get("weather"))
        name = WEATHER_NAMES.get(code) if code is not None else None
        weather = reading(name, LIVE_SOURCE, observed_utc=captured) if name else missing("unrecognised_weather_code")
    samples = session.get("weather_forecast")
    rain = missing("not_reported")
    if isinstance(samples, list) and samples and isinstance(samples[0], dict) and "rain_percentage" in samples[0]:
        number = _int(samples[0].get("rain_percentage"))
        if number is not None and 0 <= number <= 100:
            rain = reading(number, LIVE_SOURCE, observed_utc=captured)
        else:
            rain = missing("unusable_rain_percentage")
    return weather, rain


def _track(
    tel: Mapping[str, Any],
    brief: Mapping[str, Any],
    live: bool,
    decision_fresh: bool,
    captured: str,
) -> Fact:
    if live:
        events = tel.get("events_recent") if isinstance(tel.get("events_recent"), list) else []
        seen_red = False
        for event in events:
            if not isinstance(event, dict):
                continue
            code = str(event.get("event_type") or "")
            if code == "LGOT":
                seen_red = False
            elif code == "RDFL":
                seen_red = True
        if seen_red:
            return reading("red", LIVE_SOURCE, observed_utc=captured)
        session_data = tel.get("session_data") if isinstance(tel.get("session_data"), dict) else {}
        if "safety_car_status" in session_data:
            status = _int(session_data.get("safety_car_status"))
            name = SAFETY_CAR_STATUS.get(status) if status is not None else None
            if name:
                return reading(name, LIVE_SOURCE, observed_utc=captured)
            return missing("unrecognised_track_status")
    track = brief.get("track") if isinstance(brief.get("track"), dict) else {}
    phase = str(track.get("phase") or "")
    if phase in {"green", "sc", "vsc", "red", "formation"}:
        return reading(
            phase,
            BRIEF_SOURCE,
            fresh=decision_fresh,
            reason=None if decision_fresh else "stale",
            observed_utc=captured,
        )
    return missing("not_reported")


def _radio(radio: Any, now: datetime, captured: str) -> Fact:
    rows = _radio_rows(radio)
    if rows is None:
        return missing("not_reported", source="live_radio")
    texts = []
    newest: Optional[datetime] = None
    for row in rows:
        if isinstance(row, str):
            text = " ".join(row.split())
            stamp = None
        elif isinstance(row, dict):
            text = " ".join(str(row.get("text") or "").split())
            stamp = _parse_utc(row.get("emitted_utc") or row.get("utc"))
        else:
            continue
        if not text:
            continue
        texts.append(text)
        if stamp is not None and (newest is None or stamp > newest):
            newest = stamp
    if not texts:
        return missing("not_reported", source="live_radio")
    age = None if newest is None else (now - newest).total_seconds()
    fresh = newest is None or (age is not None and 0 <= age <= DECISION_STALE_S)
    return reading(
        texts[-5:],
        "live_radio",
        fresh=fresh,
        reason=None if fresh else "stale",
        age_s=age,
        observed_utc=captured if newest is None else _iso(newest),
    )


def _radio_rows(radio: Any) -> Optional[list[Any]]:
    if radio is None:
        return None
    if isinstance(radio, list):
        return radio
    if isinstance(radio, dict):
        rows = radio.get("messages")
        if isinstance(rows, list):
            return rows
        return []
    return None


def _coerce(kind: str, value: Any) -> Any:
    if kind == "str":
        text = " ".join(str(value).split())
        return text or None
    if kind == "int":
        number = _int(value)
        return number
    if kind == "number":
        number = _num(value)
        if number is None:
            return None
        if float(number).is_integer():
            return int(number)
        return round(float(number), 1)
    return value


def _phase_fact(value: Any, source: str, moment: str) -> Fact:
    if value is None:
        return missing("not_in_fixture", source=source)
    phase = str(value)
    if phase not in LIFECYCLE_PHASES:
        return missing("unrecognised_session_phase", source=source)
    return reading(phase, source, observed_utc=moment)


def _track_fact(value: Any, source: str, moment: str) -> Fact:
    if value is None:
        return missing("not_in_fixture", source=source)
    phase = str(value)
    if phase not in {"green", "sc", "vsc", "red", "formation"}:
        return missing("unrecognised_track_status", source=source)
    return reading(phase, source, observed_utc=moment)


def _window_fact(
    value: Any,
    source: str,
    moment: str,
    *,
    fresh: bool,
    age_s: Optional[float],
    stale_reason: Optional[str] = None,
) -> Fact:
    if not isinstance(value, dict):
        return missing("not_reported" if source != SYNTHETIC_SOURCE else "not_in_fixture", source=source)
    first = _int(value.get("first_lap"))
    last = _int(value.get("last_lap"))
    if first is None or last is None or first < 1 or last < first:
        return missing("unusable_pit_window", source=source)
    return reading(
        {"first_lap": first, "last_lap": last},
        source,
        fresh=fresh,
        reason=None if fresh else (stale_reason or "stale"),
        age_s=age_s,
        observed_utc=moment or None,
    )


def _damage_fact(value: Any, source: str, moment: str, *, missing_reason: str) -> Fact:
    if value is None:
        return missing(missing_reason, source=source)
    if not isinstance(value, dict):
        return missing("unusable_fixture_value", source=source)
    mapped: dict[str, int] = {}
    for key in ("front_wing", "rear_wing", "engine", "gearbox", "drs"):
        if key not in value or value.get(key) is None:
            continue
        number = _int(value.get(key))
        if number is None:
            return missing("unusable_fixture_value", source=source)
        mapped[key] = number
    if not mapped:
        return missing(missing_reason, source=source)
    return reading(mapped, source, observed_utc=moment)


def _radio_fact_from_list(value: Any, source: str, moment: str, *, fresh: bool) -> Fact:
    if value is None:
        return missing("not_in_fixture", source=source)
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return missing("unusable_fixture_value", source=source)
    texts = [" ".join(str(item).split()) for item in value if str(item or "").strip()]
    if not texts:
        return missing("not_in_fixture", source=source)
    return reading(texts[-5:], source, fresh=fresh, observed_utc=moment)
