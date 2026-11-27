"""Build RaceFacts from a telemetry snapshot and a Phase 5 brief.

This wraps ``voice_talkback.context.build_context`` and reads two fields that
the wrapper does not expose: ``battery.ers_store_pct`` and ``race_state``
penalties and warnings. It does not call ``pit_window.decide``,
``strategy_sim.simulate``, or ``decision_engine.decide``. A missing or stale
reading stays absent and is named in ``RaceFacts.unknown``.

The talkback package marker imports the answer layer, and that layer imports
the strategy simulator. This module loads ``context.py`` by path so the
read-only picture does not pull that import.

Opponent pace, one lap
----------------------
``pace_delta_per_lap_ms = opponent_last_lap_ms - player_last_lap_ms``

Both times are official last-lap times on the lap-data rows, inside the same
40 000 ms to 180 000 ms window ``build_context`` already uses. When both cars
publish a current lap number, those laps must match. Positive means the other
car was slower on that lap. Negative means the other car was faster. This is
one lap, not a rolling average. ``Fact.source`` is ``calc:last_lap_delta``.

Gap trend
---------
``gap_trend_s = current_gap_s - previous_gap_s``

Computed only when ``previous`` is a RaceFacts and both gaps are fresh
observed gaps. Negative means the gap closed. ``Fact.source`` is
``calc:gap_trend``.

ERS
---
``ers_pct`` is ``battery.ers_store_pct * 100``, rounded to one decimal.
The UDP field is a fraction from 0 to 1. Multiplying by 100 changes the unit.
It is not a model. The car-status merge does not stamp a battery clock, so a
present in-range key is the latest merged reading and a missing key is unknown.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.contract import (
    CAR_DETAIL_NAMES,
    DECISION_FACT_NAMES,
    LIVE_FACT_NAMES,
    SOURCE_GAP_TREND,
    SOURCE_PACE_DELTA,
    TREND_FACT_NAMES,
    CarRef,
    Fact,
    RaceFacts,
)
from telemetry.opponent_field import STALE_SECONDS
from telemetry.weather_snapshot import FRESH_SECONDS

# Spoken names for the F1 26 actual-compound ids. Copied from the public map
# in feature_validator so this module does not import the database loader.
_COMPOUND_NAMES = {
    7: "Intermediate",
    8: "Wet",
    16: "C5",
    17: "C4",
    18: "C3",
    19: "C2",
    20: "C1",
    21: "C0",
    22: "C6",
}
_WEAR_KEYS = ("tyre_wear_fl", "tyre_wear_fr", "tyre_wear_rl", "tyre_wear_rr")
_DAMAGE_KEYS = (
    "tyre_damage_fl",
    "tyre_damage_fr",
    "tyre_damage_rl",
    "tyre_damage_rr",
    "front_wing_damage",
    "front_wing_damage_left",
    "front_wing_damage_right",
    "rear_wing_damage",
    "floor_damage",
    "diffuser_damage",
    "sidepod_damage",
    "engine_damage",
    "gearbox_damage",
    "drs_fault",
)
_SAFETY_BY_CODE = {0: "none", 1: "sc", 2: "vsc", 3: "formation"}
_BRIEF_RACE_CONTROL = frozenset({"sc", "vsc", "red", "green"})
_MIN_LAP_MS = 40_000
_MAX_LAP_MS = 180_000
_FRESH_BRIEF_AGE_S = 12
_STALE_BRIEF_AGE_S = 600
_INTRO_LIVE = (
    "position",
    "total_laps",
    "tyre_compound",
    "tyre_age",
    "fuel_surplus_laps",
    "weather",
    "safety_car",
)

_build_context = None


def _load_build_context():
    """Return build_context without importing the talkback package marker."""
    global _build_context
    if _build_context is not None:
        return _build_context
    path = Path(__file__).resolve().parents[1] / "voice_talkback" / "context.py"
    name = "telemetry.engineer_v2._readonly_talkback_context"
    module = sys.modules.get(name)
    if module is None:
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    _build_context = module.build_context
    return _build_context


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


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _clock_ok(now: Any, stamp: Any, window: float) -> Optional[bool]:
    """True when the stamp is inside the window, False when stale, None when unclocked."""
    current = _num(now)
    source = _num(stamp)
    if current is None or source is None:
        return None
    return 0 <= (current - source) <= window


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _prepare_brief(brief: Optional[Mapping[str, Any]], now: datetime) -> dict[str, Any]:
    """Copy the brief. The synthetic fixture uses ``fresh`` and ``stale`` tokens.

    A real brief carries an ISO timestamp and is left unchanged. ``fresh`` means
    the call was written a few seconds ago. ``stale`` means it is older than the
    180 second decision window. The token is not a pit call.
    """
    data = dict(brief or {})
    stamp = data.get("updated_utc")
    if stamp == "fresh":
        moment = now - timedelta(seconds=_FRESH_BRIEF_AGE_S)
        data["updated_utc"] = moment.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    elif stamp == "stale":
        moment = now - timedelta(seconds=_STALE_BRIEF_AGE_S)
        data["updated_utc"] = moment.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    return data


def _valid_lap_ms(value: Any) -> Optional[int]:
    number = _int(value)
    if number is None or number < _MIN_LAP_MS or number > _MAX_LAP_MS:
        return None
    return number


def _progress_fresh(telemetry: Mapping[str, Any]) -> bool:
    return _clock_ok(telemetry.get("session_time"), telemetry.get("cars_progress_session_time"), STALE_SECONDS) is True


def _tyre_fresh(telemetry: Mapping[str, Any]) -> bool:
    tyres = _mapping(telemetry.get("tyre_data"))
    stamp = tyres.get("timestamp")
    if stamp is None:
        stamp = telemetry.get("cars_compounds_session_time")
    return _clock_ok(telemetry.get("session_time"), stamp, STALE_SECONDS) is True


def _session_fresh(telemetry: Mapping[str, Any]) -> bool:
    return _clock_ok(telemetry.get("session_time"), telemetry.get("weather_session_time"), FRESH_SECONDS) is True


def _track(telemetry: Mapping[str, Any], ctx: Any) -> tuple[Optional[int], Optional[str]]:
    """Circuit identity already written on the snapshot. No catalog lookup."""
    life = _mapping(telemetry.get("session_lifecycle"))
    user = _mapping(life.get("user_choice"))
    live = _mapping(life.get("live"))
    session = _mapping(telemetry.get("session"))
    phase = ctx.lifecycle_phase
    if phase == "pre_race_provisional":
        return ctx.provisional_track_id, _text(ctx.provisional_track_name)
    if phase != "live_confirmed":
        return None, None
    track_id = ctx.bound_track_id
    if track_id is None:
        track_id = _int(live.get("track_id"))
    if track_id is None:
        track_id = _int(session.get("track_id"))
    name = _text(live.get("track_name")) or _text(session.get("track_name"))
    if name is None and track_id is not None and _int(user.get("track_id")) == track_id:
        name = _text(user.get("track_name"))
    return track_id, name


def _fact(value: Any, source: str, unit: Optional[str] = None) -> Fact:
    return Fact(value=value, source=source, fresh=True, unit=unit)


def _compound(telemetry: Mapping[str, Any]) -> Optional[Fact]:
    if not _tyre_fresh(telemetry):
        return None
    tyres = _mapping(telemetry.get("tyre_data"))
    code = _int(tyres.get("tyre_compound_actual"))
    if code is None:
        player = _int(telemetry.get("player_car_index"))
        rows = telemetry.get("cars_compounds")
        if player is not None and isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and _int(row.get("index")) == player:
                    code = _int(row.get("tyre_compound_actual"))
                    break
    if code is None:
        return None
    visual = None
    player = _int(telemetry.get("player_car_index"))
    rows = telemetry.get("cars_compounds")
    if player is not None and isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and _int(row.get("index")) == player:
                visual = _int(row.get("tyre_compound_visual"))
                break
    from telemetry.driver_tyre_speech import driver_compound_name, learn_from_telemetry

    learn_from_telemetry(telemetry, session_uid=telemetry.get("session_uid"))
    name = driver_compound_name(
        code,
        visual=visual,
        session_uid=telemetry.get("session_uid"),
        style="radio_short",
    )
    if name is None:
        return None
    return _fact(name, "live_udp")


def _wear(telemetry: Mapping[str, Any]) -> Optional[Fact]:
    if not _tyre_fresh(telemetry):
        return None
    tyres = _mapping(telemetry.get("tyre_data"))
    values = [_num(tyres.get(key)) for key in _WEAR_KEYS]
    present = [value for value in values if value is not None]
    if not present:
        return None
    average = round(sum(present) / len(present), 1)
    return _fact(average, "live_udp", "pct")


def _tyre_age(telemetry: Mapping[str, Any]) -> Optional[Fact]:
    if not _tyre_fresh(telemetry):
        return None
    tyres = _mapping(telemetry.get("tyre_data"))
    if "tyre_age_laps" not in tyres:
        return None
    age = _int(tyres.get("tyre_age_laps"))
    if age is None or age < 0:
        return None
    return _fact(age, "live_udp", "laps")


def _fuel(telemetry: Mapping[str, Any]) -> Optional[Fact]:
    fuel = _mapping(telemetry.get("fuel"))
    raw = fuel.get("fuel_surplus_laps")
    if raw is None:
        raw = fuel.get("remaining_laps")
    if raw is None:
        return None
    laps = _num(raw)
    # 0 is not an empty tank. Restricted multiplayer fuel is also 0.
    if laps is None or laps == 0:
        return None
    return _fact(round(laps, 3), "live_udp", "laps")


def _ers(telemetry: Mapping[str, Any]) -> Optional[Fact]:
    battery = _mapping(telemetry.get("battery"))
    if "ers_store_pct" not in battery:
        return None
    fraction = _num(battery.get("ers_store_pct"))
    if fraction is None or fraction < 0 or fraction > 1:
        return None
    return _fact(round(fraction * 100.0, 1), "live_udp", "pct")


def _count(telemetry: Mapping[str, Any], key: str) -> Optional[Fact]:
    if not _progress_fresh(telemetry):
        return None
    race = telemetry.get("race_state")
    if not isinstance(race, dict) or key not in race:
        return None
    number = _int(race.get(key))
    if number is None or number < 0:
        return None
    return _fact(number, "live_udp", "count")


def _damage_snapshot(telemetry: Mapping[str, Any]) -> Optional[Fact]:
    """Damage block without UDP clock (pre-live / idle briefing)."""
    raw = telemetry.get("car_damage")
    if not isinstance(raw, dict) or not raw:
        return None
    out: dict[str, Any] = {}
    for key in _DAMAGE_KEYS:
        if key not in raw:
            continue
        number = _num(raw.get(key))
        if number is None:
            continue
        out[key] = int(number) if number == int(number) else round(number, 3)
    if not out:
        return None
    return _fact(out, "live_udp")


def _damage(telemetry: Mapping[str, Any]) -> Optional[Fact]:
    fresh = _clock_ok(
        telemetry.get("session_time"),
        telemetry.get("cars_damage_session_time"),
        STALE_SECONDS,
    )
    if fresh is not True:
        return _damage_snapshot(telemetry)
    raw = telemetry.get("car_damage")
    if not isinstance(raw, dict) or not raw:
        return None
    out: dict[str, Any] = {}
    for key in _DAMAGE_KEYS:
        if key not in raw:
            continue
        number = _num(raw.get(key))
        if number is None:
            continue
        out[key] = int(number) if number == int(number) else round(number, 3)
    if not out:
        return None
    return _fact(out, "live_udp")


def _weather(ctx: Any) -> Optional[Fact]:
    snap = ctx.weather if isinstance(ctx.weather, dict) else {}
    if snap.get("freshness_status") != "fresh":
        return None
    payload: dict[str, Any] = {"freshness_status": "fresh"}
    if snap.get("current_weather"):
        payload["condition"] = snap["current_weather"]
    if snap.get("current_weather_code") is not None:
        payload["code"] = snap["current_weather_code"]
    if snap.get("track_temperature_c") is not None:
        payload["track_temperature_c"] = snap["track_temperature_c"]
    if snap.get("air_temperature_c") is not None:
        payload["air_temperature_c"] = snap["air_temperature_c"]
    samples = snap.get("forecast_samples") if isinstance(snap.get("forecast_samples"), list) else []
    if samples:
        payload["forecast_samples"] = [dict(item) for item in samples if isinstance(item, dict)]
    if snap.get("forecast_accuracy"):
        payload["forecast_accuracy"] = snap["forecast_accuracy"]
    if samples and isinstance(samples[0], dict) and samples[0].get("rain_percentage") is not None:
        payload["rain_percentage"] = samples[0]["rain_percentage"]
    if len(payload) <= 1:
        return None
    return _fact(payload, "live_udp")


def _safety(telemetry: Mapping[str, Any], brief: Mapping[str, Any], decision_fresh: bool) -> Optional[Fact]:
    session = _mapping(telemetry.get("session"))
    code = _int(session.get("safety_car_status")) if "safety_car_status" in session else None
    packet = _SAFETY_BY_CODE.get(code) if code is not None else None
    track = _mapping(brief.get("track"))
    phase = str(track.get("phase") or "")
    if decision_fresh and phase in _BRIEF_RACE_CONTROL and phase != packet:
        return _fact(phase, "phase5_brief")
    if packet is None:
        return None
    return _fact(packet, "live_udp")


def _gap_seconds(gap: Any) -> Optional[Fact]:
    source = str(getattr(gap, "source", "") or "")
    if source == "leading":
        return _fact(0.0, "leading", "s")
    if source != "observed_udp":
        return None
    ms = _int(getattr(gap, "ms", None))
    if ms is None or ms <= 0:
        return None
    return _fact(round(ms / 1000.0, 3), "observed_udp", "s")


def _car_at(ctx: Any, position: Optional[int]) -> Optional[dict[str, Any]]:
    if position is None:
        return None
    found = [car for car in ctx.field_cars or [] if _int(car.get("position")) == position]
    if len(found) != 1:
        return None
    return found[0]


def _pace_delta(player_ms: Optional[int], other_ms: Optional[int], player_lap: Optional[int], other_lap: Optional[int]) -> Optional[int]:
    """Opponent last lap minus the player's last lap. See the module docstring."""
    if player_ms is None or other_ms is None:
        return None
    if player_lap is None or other_lap is None or player_lap != other_lap:
        return None
    return int(other_ms) - int(player_ms)


def _car_ref(
    ctx: Any,
    gap: Any,
    *,
    player_ms: Optional[int],
    player_lap: Optional[int],
) -> Optional[CarRef]:
    source = str(getattr(gap, "source", "") or "")
    if source == "leading":
        return CarRef(source="leading", fresh=True)
    if source != "observed_udp":
        return None
    position = _int(getattr(gap, "position", None))
    row = _car_at(ctx, position)
    if row is None:
        return None
    last = _valid_lap_ms(row.get("last_lap_time_ms"))
    other_lap = _int(row.get("current_lap_num"))
    delta = _pace_delta(player_ms, last, player_lap, other_lap)
    return CarRef(
        vehicle_idx=_int(row.get("vehicle_idx")),
        name=_text(row.get("name")),
        position=position,
        last_lap_ms=None if last is None else _fact(last, "live_udp", "ms"),
        pace_delta_per_lap_ms=None if delta is None else _fact(delta, SOURCE_PACE_DELTA, "ms"),
        source="observed_udp",
        fresh=True,
    )


def _trend(current: Optional[Fact], previous: Optional[Fact]) -> Optional[Fact]:
    if current is None or previous is None or not current.fresh or not previous.fresh:
        return None
    now = _num(current.value)
    then = _num(previous.value)
    if now is None or then is None:
        return None
    return _fact(round(now - then, 3), SOURCE_GAP_TREND, "s")


def _box_source(brief: Mapping[str, Any]) -> Optional[str]:
    if brief.get("box_source"):
        return str(brief.get("box_source"))
    decision = brief.get("decision")
    if isinstance(decision, dict) and decision.get("box_source"):
        return str(decision.get("box_source"))
    return None


def _radio_action(brief: Mapping[str, Any]) -> Optional[str]:
    if brief.get("radio_action") in (None, ""):
        return None
    return str(brief.get("radio_action"))


def _reason(brief: Mapping[str, Any]) -> Optional[str]:
    text = brief.get("decision_reason")
    if text in (None, ""):
        text = brief.get("reason")
    if text in (None, ""):
        return None
    return str(text)


def _window(strategy: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    window = strategy.get("pit_window")
    if not isinstance(window, dict):
        return None
    if window.get("first_lap") is None and window.get("last_lap") is None:
        return None
    copied = {
        "first_lap": _int(window.get("first_lap")),
        "last_lap": _int(window.get("last_lap")),
    }
    laps = window.get("laps")
    if isinstance(laps, list):
        copied["laps"] = [int(lap) for lap in laps if _int(lap) is not None]
    return copied


def _note_car(missing: set[str], slot: str, car: Optional[CarRef]) -> None:
    if car is None:
        missing.add(slot)
        return
    if car.source == "leading":
        return
    if car.last_lap_ms is None:
        missing.add(f"{slot}.last_lap_ms")
    if car.pace_delta_per_lap_ms is None:
        missing.add(f"{slot}.pace_delta_per_lap_ms")


def _ordered_unknown(missing: set[str], *, trends: bool) -> list[str]:
    names: list[str] = []
    for name in ("session_uid", "track_id", "track_name"):
        if name in missing:
            names.append(name)
    for name in LIVE_FACT_NAMES:
        if name in missing:
            names.append(name)
        if name in ("car_ahead", "car_behind"):
            for detail in CAR_DETAIL_NAMES:
                dotted = f"{name}.{detail}"
                if dotted in missing:
                    names.append(dotted)
    for name in DECISION_FACT_NAMES:
        if name in missing:
            names.append(name)
    if "decision_age_s" in missing:
        names.append("decision_age_s")
    if trends:
        for name in TREND_FACT_NAMES:
            if name in missing:
                names.append(name)
    return names


def _intro_allowed(facts: RaceFacts) -> tuple[str, ...]:
    if facts.lifecycle_phase == "pre_race_provisional":
        return ("track_name",) if facts.track_name else ()
    if facts.lifecycle_phase != "live_confirmed":
        return ()
    allowed: list[str] = []
    if facts.track_name:
        allowed.append("track_name")
    for name in _INTRO_LIVE:
        if getattr(facts, name) is not None:
            allowed.append(name)
    if facts.decision_fresh and facts.action:
        allowed.append("action")
    return tuple(allowed)


class RaceContextBuilder:
    """One read-only pass from a ``/telemetry`` snapshot and a Phase 5 brief to RaceFacts."""

    def build(
        self,
        snapshot: Optional[Mapping[str, Any]],
        brief: Optional[Mapping[str, Any]] = None,
        shadow: Optional[Mapping[str, Any]] = None,
        previous: Optional[RaceFacts] = None,
    ) -> RaceFacts:
        telemetry = dict(snapshot or {})
        moment = datetime.now(timezone.utc)
        prepared = _prepare_brief(brief, moment)
        ctx = _load_build_context()(telemetry, prepared, shadow, now=moment)
        phase = str(ctx.lifecycle_phase or "idle")
        track_id, track_name = _track(telemetry, ctx)
        facts = RaceFacts(
            session_uid=ctx.session_uid if phase == "live_confirmed" else None,
            lifecycle_phase=phase,
            bound_to_session=bool(ctx.bound_to_session) if phase == "live_confirmed" else False,
            track_id=track_id,
            track_name=track_name,
        )
        missing: set[str] = set()
        if facts.session_uid is None:
            missing.add("session_uid")
        if facts.track_id is None:
            missing.add("track_id")
        if facts.track_name is None:
            missing.add("track_name")

        facts.damage = _damage(telemetry)
        if facts.damage is not None:
            missing.discard("damage")
        live = phase == "live_confirmed"
        if not live:
            missing.update(LIVE_FACT_NAMES)
            missing.update(DECISION_FACT_NAMES)
            missing.add("decision_age_s")
            if facts.damage is None:
                missing.add("damage")
            else:
                missing.discard("damage")
            facts.intro_allowed_facts = _intro_allowed(facts)
            facts.unknown = _ordered_unknown(missing, trends=False)
            return facts

        progress_fresh = _progress_fresh(telemetry)
        if ctx.position_source == "observed_udp" and ctx.position is not None:
            facts.position = _fact(int(ctx.position), "observed_udp", "position")
        else:
            missing.add("position")

        facts.gap_ahead_s = _gap_seconds(ctx.gap_ahead)
        facts.gap_behind_s = _gap_seconds(ctx.gap_behind)
        if facts.gap_ahead_s is None:
            missing.add("gap_ahead_s")
        if facts.gap_behind_s is None:
            missing.add("gap_behind_s")

        player_ms = ctx.player_last_lap_ms if progress_fresh else None
        player_lap = ctx.live_lap if progress_fresh else None
        if player_ms is not None:
            facts.player_last_lap_ms = _fact(int(player_ms), "live_udp", "ms")
        else:
            missing.add("player_last_lap_ms")

        facts.car_ahead = _car_ref(ctx, ctx.gap_ahead, player_ms=player_ms, player_lap=player_lap)
        facts.car_behind = _car_ref(ctx, ctx.gap_behind, player_ms=player_ms, player_lap=player_lap)
        _note_car(missing, "car_ahead", facts.car_ahead)
        _note_car(missing, "car_behind", facts.car_behind)

        if progress_fresh and ctx.live_lap is not None:
            facts.live_lap = _fact(int(ctx.live_lap), "live_udp", "laps")
        else:
            missing.add("live_lap")

        session_laps = _int(_mapping(telemetry.get("session")).get("total_laps"))
        if _session_fresh(telemetry) and session_laps is not None and session_laps > 0:
            facts.total_laps = _fact(session_laps, "live_udp", "laps")
        else:
            missing.add("total_laps")

        facts.tyre_compound = _compound(telemetry)
        facts.tyre_wear = _wear(telemetry)
        facts.tyre_age = _tyre_age(telemetry)
        facts.fuel_surplus_laps = _fuel(telemetry)
        facts.ers_pct = _ers(telemetry)
        facts.weather = _weather(ctx)
        facts.penalties = _count(telemetry, "penalties")
        facts.warnings = _count(telemetry, "warnings")
        facts.damage = _damage(telemetry)
        for name in (
            "tyre_compound",
            "tyre_wear",
            "tyre_age",
            "fuel_surplus_laps",
            "ers_pct",
            "weather",
            "penalties",
            "warnings",
            "damage",
        ):
            if getattr(facts, name) is None:
                missing.add(name)

        strategy = prepared.get("strategy") if isinstance(prepared.get("strategy"), dict) else {}
        facts.decision_fresh = bool(ctx.decision_fresh)
        facts.decision_age_s = ctx.decision_age_s
        if facts.decision_fresh:
            p5_call = strategy.get("call")
            if p5_call in ("BOX", "STAY_OUT"):
                facts.action = str(p5_call)
            else:
                facts.action = None if prepared.get("action") in (None, "") else str(prepared.get("action"))
            facts.reason = _reason(prepared)
            facts.box_source = _box_source(prepared)
            facts.pit_window = _window(strategy)
            facts.target_lap = _int(strategy.get("target_lap"))
            call_reason = strategy.get("call_reason")
            facts.call_reason = None if call_reason in (None, "") else str(call_reason)
            facts.radio_action = _radio_action(prepared)
            if ctx.completed_lap is not None:
                facts.completed_lap = _fact(int(ctx.completed_lap), "phase5_brief", "laps")
            else:
                missing.add("completed_lap")
            for name in DECISION_FACT_NAMES:
                if getattr(facts, name) is None:
                    missing.add(name)
        else:
            missing.update(DECISION_FACT_NAMES)
            missing.add("completed_lap")
            if facts.decision_age_s is None:
                missing.add("decision_age_s")

        facts.safety_car = _safety(telemetry, prepared, facts.decision_fresh)
        if facts.safety_car is None:
            missing.add("safety_car")

        trends = isinstance(previous, RaceFacts)
        if trends:
            facts.gap_ahead_trend_s = _trend(facts.gap_ahead_s, previous.gap_ahead_s)
            facts.gap_behind_trend_s = _trend(facts.gap_behind_s, previous.gap_behind_s)
            if facts.gap_ahead_trend_s is None:
                missing.add("gap_ahead_trend_s")
            if facts.gap_behind_trend_s is None:
                missing.add("gap_behind_trend_s")

        facts.intro_allowed_facts = _intro_allowed(facts)
        facts.unknown = _ordered_unknown(missing, trends=trends)
        return facts


def mock_session_path() -> Path:
    return Path(__file__).resolve().parent / "fixtures" / "mock_session.json"


def load_mock_session(path: Optional[Path] = None) -> dict[str, Any]:
    """Load the synthetic demo fixture. Refuses a file that is not labelled synthetic."""
    target = Path(path) if path is not None else mock_session_path()
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("synthetic") is not True:
        raise ValueError("mock session must be labelled synthetic")
    return data


def frame_inputs(frame: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], Optional[dict[str, Any]]]:
    """Return ``(telemetry, brief, shadow)`` for ``RaceContextBuilder.build``."""
    telemetry = frame.get("telemetry") if isinstance(frame.get("telemetry"), dict) else {}
    brief = frame.get("brief") if isinstance(frame.get("brief"), dict) else {}
    shadow = frame.get("shadow") if isinstance(frame.get("shadow"), dict) else None
    return telemetry, brief, shadow
