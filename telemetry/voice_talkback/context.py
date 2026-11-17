"""Build a read-only race picture for one question.

Live UDP, the Phase 5 brief, and the Phase 8 shadow file stay in separate
fields. Nothing here writes a decision or a database row.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from telemetry.opponent_field import (
    GAP_ESTIMATED,
    GAP_OBSERVED,
    STALE_SECONDS,
    snapshot_from_telemetry,
)
from telemetry.weather_snapshot import snapshot_from_telemetry as weather_from_telemetry
from telemetry.weather_strategy_shadow import evaluate as evaluate_weather

_SIGNED = 1 << 63
_MASK = (1 << 64) - 1


def uid_key(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        text = str(value).strip()
        return text or None
    if number == 0:
        return "0"
    unsigned = number & _MASK
    signed = unsigned - (1 << 64) if unsigned >= _SIGNED else unsigned
    return str(signed)


def same_uid(left: Any, right: Any) -> bool:
    a, b = uid_key(left), uid_key(right)
    if a is None or b is None:
        return False
    return a == b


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
    return int(number) if number is not None else None


def parse_utc(value: Any) -> Optional[datetime]:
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


@dataclass
class GapFact:
    ms: Optional[int] = None
    source: str = "missing"
    name: Optional[str] = None
    position: Optional[int] = None
    same_lap: Optional[bool] = None


@dataclass
class RaceContext:
    session_uid: Optional[str] = None
    session_live: bool = False
    finished: bool = False
    live_lap: Optional[int] = None
    completed_lap: Optional[int] = None
    total_laps: Optional[int] = None
    decision_fresh: bool = False
    decision_age_s: Optional[float] = None
    action: Optional[str] = None
    decision_reason: Optional[str] = None
    strategy: dict[str, Any] = field(default_factory=dict)
    forecast: dict[str, Any] = field(default_factory=dict)
    repairs: list[str] = field(default_factory=list)
    track_phase: Optional[str] = None
    position: Optional[int] = None
    position_source: str = "missing"
    gap_ahead: GapFact = field(default_factory=GapFact)
    gap_behind: GapFact = field(default_factory=GapFact)
    tyre_wear: Optional[float] = None
    tyre_age: Optional[int] = None
    wear_delta: Optional[float] = None
    tyre_life: Optional[int] = None
    tyre_life_source: str = "missing"
    fuel_surplus_laps: Optional[float] = None
    fuel_margin: Optional[float] = None
    fuel_source: str = "missing"
    damage: dict[str, Any] = field(default_factory=dict)
    weather_code: Optional[int] = None
    rain_percentage: Optional[int] = None
    track_temperature: Optional[int] = None
    safety_car: Optional[str] = None
    weather: dict[str, Any] = field(default_factory=dict)
    weather_shadow: dict[str, Any] = field(default_factory=dict)
    shadow_strategy: Optional[dict[str, Any]] = None
    shadow_rejoin: Optional[dict[str, Any]] = None
    shadow_state: str = "missing"
    last_message: Optional[str] = None
    style: str = "calm"
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    field_cars: list[dict[str, Any]] = field(default_factory=list)
    player_last_lap_ms: Optional[int] = None
    pace_delta_ms: Optional[float] = None
    # Pre-race identity. Defaults keep a context with no lifecycle block unverified.
    lifecycle_phase: str = "idle"
    lifecycle_provisional: bool = False
    provisional_track_id: Optional[int] = None
    provisional_track_name: Optional[str] = None
    bound_to_session: bool = False
    bound_session_uid: Optional[str] = None
    bound_track_id: Optional[int] = None
    bound_prior_session_uids: tuple[str, ...] = ()
    telemetry_snapshot: dict[str, Any] = field(default_factory=dict, repr=False)
    brief_snapshot: dict[str, Any] = field(default_factory=dict, repr=False)


def _live_lap(telemetry: Mapping[str, Any]) -> Optional[int]:
    from telemetry.formation_hold import effective_live_race_lap, in_formation_hold

    tel = dict(telemetry) if isinstance(telemetry, dict) else {}
    if in_formation_hold(tel):
        return None
    mapped = effective_live_race_lap(tel)
    if mapped is not None:
        return mapped
    lap = telemetry.get("lap") if isinstance(telemetry.get("lap"), dict) else {}
    race = telemetry.get("race_state") if isinstance(telemetry.get("race_state"), dict) else {}
    for value in (lap.get("current_lap_num"), race.get("lap_number")):
        number = _int(value)
        if number is not None and number >= 1:
            return number
    return None


def _player_context_lap(telemetry: Mapping[str, Any], raw_player_lap: Optional[int]) -> Optional[int]:
    from telemetry.formation_hold import in_formation_hold

    if in_formation_hold(dict(telemetry) if isinstance(telemetry, dict) else {}):
        return None
    live = _live_lap(telemetry)
    return live if live is not None else raw_player_lap


def _player_row(telemetry: Mapping[str, Any]) -> dict[str, Any]:
    index = _int(telemetry.get("player_car_index"))
    rows = telemetry.get("cars_progress")
    if index is None or not isinstance(rows, list):
        return {}
    for row in rows:
        if isinstance(row, dict) and _int(row.get("index")) == index:
            return row
    return {}


def _names(telemetry: Mapping[str, Any]) -> dict[int, str]:
    out: dict[int, str] = {}
    rows = telemetry.get("participants")
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        idx = _int(row.get("vehicle_idx", row.get("index")))
        name = " ".join(str(row.get("name") or "").split())
        if idx is None or not name or name.lower() == "player":
            continue
        out[idx] = name
    return out


def _fresh(telemetry: Mapping[str, Any], stamp_key: str) -> bool:
    now = _num(telemetry.get("session_time"))
    stamp = _num(telemetry.get(stamp_key))
    if now is None or stamp is None:
        return False
    return 0 <= (now - stamp) <= STALE_SECONDS


def _gap_fact(
    *,
    role: str,
    player_position: Optional[int],
    player_lap: Optional[int],
    progress_fresh: bool,
    player_source: str,
    cars: list[dict[str, Any]],
    names: dict[int, str],
) -> GapFact:
    if player_position == 1 and role == "ahead" and progress_fresh and player_source == GAP_OBSERVED:
        return GapFact(source="leading", position=1)
    if player_position is None or not progress_fresh or player_source != GAP_OBSERVED:
        source = "stale" if player_position is not None and not progress_fresh else "missing"
        if player_source == GAP_ESTIMATED:
            source = "estimated_from_distance"
        elif not progress_fresh and player_position is not None:
            source = "stale"
        return GapFact(source=source)
    target_pos = player_position - 1 if role == "ahead" else player_position + 1
    if target_pos < 1:
        return GapFact(source="leading" if role == "ahead" else "missing", position=player_position)
    found = [car for car in cars if _int(car.get("position")) == target_pos]
    if len(found) != 1:
        source = "none" if role == "behind" else "missing"
        return GapFact(source=source, position=player_position)
    car = found[0]
    lap = _int(car.get("current_lap_num"))
    same = None if player_lap is None or lap is None else lap == player_lap
    if same is False:
        return GapFact(source="different_lap", position=target_pos, same_lap=False, name=names.get(_int(car.get("vehicle_idx")) or -1))
    source = str(car.get("gap_source") or "missing")
    if source == GAP_ESTIMATED or not car.get("gap_usable"):
        return GapFact(
            source="estimated_from_distance" if source == GAP_ESTIMATED else "stale",
            position=target_pos,
            same_lap=same,
            name=names.get(_int(car.get("vehicle_idx")) or -1),
        )
    if source != GAP_OBSERVED:
        return GapFact(source=source or "missing", position=target_pos, same_lap=same)
    if role == "ahead":
        ms = _int(car.get("delta_to_car_in_front_ms"))
        # The car ahead stores the gap in its own front delta only when it is not the reference.
        # The player's measured gap to that car is the authoritative ahead gap.
        return GapFact(source="pending_player", position=target_pos, same_lap=same, name=names.get(_int(car.get("vehicle_idx")) or -1), ms=ms)
    ms = _int(car.get("delta_to_car_in_front_ms"))
    if ms is None or ms <= 0:
        return GapFact(source="missing", position=target_pos, same_lap=same)
    return GapFact(
        ms=ms,
        source=GAP_OBSERVED,
        position=target_pos,
        same_lap=same,
        name=names.get(_int(car.get("vehicle_idx")) or -1),
    )


def _decision_fresh(
    brief: Mapping[str, Any],
    telemetry: Mapping[str, Any],
    now: datetime,
    stale_s: float,
) -> tuple[bool, Optional[float]]:
    updated = parse_utc(brief.get("updated_utc"))
    if updated is None:
        return False, None
    age = (now - updated).total_seconds()
    if age > stale_s:
        return False, age
    tuid = telemetry.get("session_uid")
    buid = brief.get("session_uid")
    if uid_key(tuid) not in (None, "0") and uid_key(buid) not in (None, "0") and not same_uid(tuid, buid):
        return False, age
    live = _live_lap(telemetry)
    brief_live = _int(brief.get("live_lap"))
    if live is not None and brief_live is not None and live > brief_live + 1:
        return False, age
    return True, age


def _weather_view(tel: Mapping[str, Any], strategy: Mapping[str, Any], live: Optional[int], action: Optional[str]) -> dict[str, Any]:
    snap = weather_from_telemetry(tel)
    window = strategy.get("pit_window") if isinstance(strategy.get("pit_window"), dict) else {}
    pit = _int(window.get("first_lap"))
    if pit is None:
        pit = _int(strategy.get("target_lap"))
    player = _player_row(tel)
    lap_ms = _num(player.get("last_lap_time_ms"))
    lap_s = None if lap_ms is None or lap_ms < 5000 else lap_ms / 1000.0
    shadow = evaluate_weather(
        snap,
        live_lap=live,
        pit_lap=pit,
        lap_time_s=lap_s,
        phase5_action=action,
    )
    snap = dict(snap)
    snap["shadow"] = shadow
    return snap


def _valid_lap_ms(value: Any) -> Optional[int]:
    number = _int(value)
    if number is None or number < 40000 or number > 180000:
        return None
    return number


def _named_cars(cars: list[dict[str, Any]], names: dict[int, str], player: Optional[int]) -> list[dict[str, Any]]:
    named: list[dict[str, Any]] = []
    for car in cars:
        idx = _int(car.get("vehicle_idx"))
        named.append(
            {
                "vehicle_idx": idx,
                "name": names.get(idx) if idx is not None else None,
                "position": car.get("position"),
                "last_lap_time_ms": _valid_lap_ms(car.get("last_lap_time_ms")),
                "current_lap_num": car.get("current_lap_num"),
                "compound_actual": car.get("compound_actual"),
                "tyre_age_laps": car.get("tyre_age_laps"),
                "in_pit": car.get("in_pit"),
                "player": idx is not None and idx == player,
            }
        )
    return named


def load_shadow_row(root: Path, session_uid: Any) -> tuple[str, Optional[dict[str, Any]]]:
    key = uid_key(session_uid)
    if key in (None, "0") or not root.exists():
        return "missing", None
    paths = [root / f"session_{key}" / "shadow_strategy.jsonl"]
    if session_uid is not None:
        paths.append(root / f"session_{session_uid}" / "shadow_strategy.jsonl")
    chosen = next((path for path in paths if path.is_file()), None)
    if chosen is None:
        return "missing", None
    last: Optional[dict[str, Any]] = None
    try:
        lines = chosen.read_text(encoding="utf-8").splitlines()
    except OSError:
        return "missing", None
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict) or row.get("error"):
            continue
        if not same_uid(row.get("session_uid"), key):
            continue
        last = row
    if last is None:
        return "missing", None
    return "ok", last


def build_context(
    telemetry: Optional[Mapping[str, Any]] = None,
    brief: Optional[Mapping[str, Any]] = None,
    shadow: Optional[Mapping[str, Any]] = None,
    *,
    shadow_state: str = "missing",
    last_message: Optional[str] = None,
    style: str = "calm",
    now: Optional[datetime] = None,
    decision_stale_s: float = 180.0,
) -> RaceContext:
    tel = dict(telemetry or {})
    brief_map = dict(brief or {})
    moment = now or datetime.now(timezone.utc)
    uid = tel.get("session_uid")
    if uid_key(uid) in (None, "0"):
        uid = brief_map.get("session_uid")
    live = _live_lap(tel)
    player = _player_row(tel)
    progress_fresh = _fresh(tel, "cars_progress_session_time")
    player_source = str(player.get("delta_source") or player.get("position_source") or "missing")
    position = _int(player.get("position"))
    position_source = str(player.get("position_source") or "missing")
    if position is None or position_source != GAP_OBSERVED or not progress_fresh:
        brief_pos = _int(brief_map.get("position"))
        if position is None and brief_pos is not None:
            position = brief_pos
            position_source = "phase5_brief"
        elif not progress_fresh and position is not None:
            position_source = "stale"
    snapshot = snapshot_from_telemetry(tel) if tel else {"cars": []}
    cars = [car for car in snapshot.get("cars") or [] if isinstance(car, dict)]
    names = _names(tel)
    ahead = _gap_fact(
        role="ahead",
        player_position=position if position_source == GAP_OBSERVED else _int(player.get("position")),
        player_lap=_player_context_lap(tel, _int(player.get("current_lap_num"))),
        progress_fresh=progress_fresh,
        player_source=str(player.get("delta_source") or "missing"),
        cars=cars,
        names=names,
    )
    if ahead.source == "pending_player":
        ms = _int(player.get("delta_to_car_in_front_ms"))
        if str(player.get("delta_source")) == GAP_OBSERVED and ms is not None and ms > 0 and progress_fresh:
            ahead.ms = ms
            ahead.source = GAP_OBSERVED
        elif str(player.get("delta_source")) == GAP_ESTIMATED:
            ahead.ms = None
            ahead.source = "estimated_from_distance"
        else:
            ahead.ms = None
            ahead.source = "stale" if not progress_fresh else "missing"
    behind = _gap_fact(
        role="behind",
        player_position=_int(player.get("position")) if progress_fresh else None,
        player_lap=_player_context_lap(tel, _int(player.get("current_lap_num"))),
        progress_fresh=progress_fresh,
        player_source=str(player.get("position_source") or "missing"),
        cars=cars,
        names=names,
    )
    fresh, age = _decision_fresh(brief_map, tel, moment, decision_stale_s)
    strategy = brief_map.get("strategy") if isinstance(brief_map.get("strategy"), dict) else {}
    forecast = brief_map.get("forecast") if isinstance(brief_map.get("forecast"), dict) else {}
    tyres = brief_map.get("tyres") if isinstance(brief_map.get("tyres"), dict) else {}
    live_tyres = tel.get("tyre_data") if isinstance(tel.get("tyre_data"), dict) else {}
    wear_vals = []
    for key in ("tyre_wear_fl", "tyre_wear_fr", "tyre_wear_rl", "tyre_wear_rr"):
        number = _num(live_tyres.get(key))
        if number is not None:
            wear_vals.append(number)
    session = tel.get("session") if isinstance(tel.get("session"), dict) else {}
    total = _int(session.get("total_laps")) or _int(strategy.get("total_laps")) or _int(brief_map.get("total_laps"))
    fuel = tel.get("fuel") if isinstance(tel.get("fuel"), dict) else {}
    fuel_surplus_laps = _num(fuel.get("fuel_surplus_laps"))
    if fuel_surplus_laps is None:
        fuel_surplus_laps = _num(fuel.get("remaining_laps"))
    fuel_source = "missing"
    if fuel_surplus_laps is not None and fuel_surplus_laps != 0:
        fuel_source = "live_udp"
    elif fresh and forecast.get("available") and forecast.get("fuel_margin_laps") is not None:
        fuel_source = "phase5_forecast"
    damage = tel.get("car_damage") if isinstance(tel.get("car_damage"), dict) else {}
    track = brief_map.get("track") if isinstance(brief_map.get("track"), dict) else {}
    result = _int(player.get("result_status"))
    finished = result == 3 or (total is not None and live is not None and live > total)
    live_session = uid_key(tel.get("session_uid")) not in (None, "0") and not finished
    life = None
    life_source = "missing"
    if fresh and forecast.get("available") and forecast.get("tyre_laps_to_cliff") is not None:
        life = _int(forecast.get("tyre_laps_to_cliff"))
        life_source = "phase5_forecast"
    shadow_map = dict(shadow) if isinstance(shadow, dict) else None
    state = shadow_state
    rejoin = None
    strategy_shadow = None
    if shadow_map:
        strategy_shadow = shadow_map.get("strategy") if isinstance(shadow_map.get("strategy"), dict) else None
        rejoin = shadow_map.get("rejoin") if isinstance(shadow_map.get("rejoin"), dict) else None
        completed = _int(brief_map.get("lap"))
        shadow_lap = _int(shadow_map.get("completed_lap"))
        if not same_uid(shadow_map.get("session_uid"), uid):
            state = "other_session"
            strategy_shadow = None
            rejoin = None
        elif completed is not None and shadow_lap is not None and shadow_lap < completed - 1:
            state = "stale"
        elif state == "missing":
            state = "ok"
    safety_name = None
    phase = str(track.get("phase")) if track.get("phase") else None
    if phase in ("sc", "vsc", "red", "green"):
        safety_name = phase
    else:
        code = _int(session.get("safety_car_status"))
        safety_name = {0: "none", 1: "sc", 2: "vsc", 3: "formation"}.get(code)
    rain = None
    samples = session.get("weather_forecast")
    if isinstance(samples, list) and samples and isinstance(samples[0], dict):
        rain = _int(samples[0].get("rain_percentage"))
    lifecycle_block = tel.get("session_lifecycle") if isinstance(tel.get("session_lifecycle"), dict) else {}
    life_phase = str(lifecycle_block.get("phase") or "idle")
    if life_phase not in (
        "idle",
        "pre_race_provisional",
        "live_confirmed",
        "mismatch",
        "ended",
        "interrupted",
    ):
        life_phase = "idle"
    user_choice = lifecycle_block.get("user_choice") if isinstance(lifecycle_block.get("user_choice"), dict) else {}
    binding = lifecycle_block.get("binding") if isinstance(lifecycle_block.get("binding"), dict) else {}
    prior_raw = binding.get("prior_session_uids") if isinstance(binding.get("prior_session_uids"), list) else []
    bound = life_phase == "live_confirmed" and bool(binding.get("bound_to_session"))
    return RaceContext(
        session_uid=uid_key(uid),
        session_live=live_session,
        finished=finished,
        live_lap=live,
        completed_lap=_int(brief_map.get("lap")),
        total_laps=total,
        decision_fresh=fresh,
        decision_age_s=age,
        action=None if brief_map.get("action") in (None, "") else str(brief_map.get("action")),
        decision_reason=None if not brief_map.get("decision_reason") else str(brief_map.get("decision_reason")),
        strategy=strategy,
        forecast=forecast,
        repairs=[str(item) for item in brief_map.get("repairs") or [] if item],
        track_phase=str(track.get("phase")) if track.get("phase") else None,
        position=position,
        position_source=position_source,
        gap_ahead=ahead,
        gap_behind=behind,
        tyre_wear=(sum(wear_vals) / len(wear_vals)) if wear_vals else _num(tyres.get("wear_avg_end")),
        tyre_age=_int(live_tyres.get("tyre_age_laps") if live_tyres.get("tyre_age_laps") not in (None, "") else tyres.get("tyre_age_at_start")),
        wear_delta=_num(tyres.get("wear_delta_avg")),
        tyre_life=life,
        tyre_life_source=life_source,
        fuel_surplus_laps=fuel_surplus_laps if fuel_source == "live_udp" else None,
        fuel_margin=_num(forecast.get("fuel_margin_laps")) if fresh and forecast.get("available") else None,
        fuel_source=fuel_source,
        damage=damage,
        weather_code=_int(session.get("weather")),
        rain_percentage=rain,
        track_temperature=_int(session.get("track_temperature")),
        safety_car=safety_name,
        weather=_weather_view(tel, strategy, live, None if brief_map.get("action") in (None, "") else str(brief_map.get("action"))),
        weather_shadow={},
        shadow_strategy=strategy_shadow,
        shadow_rejoin=rejoin,
        shadow_state=state,
        last_message=last_message,
        style=style if style in ("calm", "concise", "firm") else "calm",
        now=moment,
        field_cars=_named_cars(cars, names, _int(tel.get("player_car_index"))),
        player_last_lap_ms=_valid_lap_ms(player.get("last_lap_time_ms")),
        pace_delta_ms=_num((brief_map.get("pace") or {}).get("delta_previous_lap_ms") if isinstance(brief_map.get("pace"), dict) else None),
        lifecycle_phase=life_phase,
        lifecycle_provisional=life_phase == "pre_race_provisional",
        provisional_track_id=_int(user_choice.get("track_id")),
        provisional_track_name=None if not user_choice.get("track_name") else str(user_choice.get("track_name")),
        bound_to_session=bound,
        bound_session_uid=uid_key(binding.get("session_uid")) if bound else None,
        bound_track_id=_int(binding.get("track_id")) if bound else None,
        bound_prior_session_uids=tuple(str(item) for item in prior_raw if item not in (None, "")),
        telemetry_snapshot=dict(tel),
        brief_snapshot=dict(brief_map),
    )
