"""Telemetry-grounded answers.

Phase 5 is the only operational pit authority. Phase 8 shadow results are
spoken as estimates. A missing number is refused rather than filled in.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from telemetry.opponent_field import GAP_OBSERVED
from telemetry.pit_instruction import box_reminder, visual_tyre_name
from telemetry.voice_talkback.context import RaceContext
from telemetry.voice_talkback.intents import classify

_ONES = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_HIGH_TRAFFIC = frozenset({"close_group", "pit_train", "close_traffic", "slower_traffic"})
_WEATHER = {
    0: "Clear.",
    1: "Light cloud.",
    2: "Overcast.",
    3: "Light rain.",
    4: "Heavy rain.",
    5: "Storm.",
}
_DAMAGE = (
    ("front_wing_damage", "Front wing"),
    ("rear_wing_damage", "Rear wing"),
    ("floor_damage", "Floor"),
    ("diffuser_damage", "Diffuser"),
    ("sidepod_damage", "Sidepod"),
    ("engine_damage", "Engine"),
    ("gearbox_damage", "Gearbox"),
)
_TRACK = {
    "sc": "Safety car is out.",
    "vsc": "Virtual safety car.",
    "red": "Red flag.",
    "green": "Green flag.",
    "none": "No safety car or flag called.",
    "formation": "Formation lap.",
}


@dataclass
class Answer:
    text: str
    intent: str
    sources: list[str] = field(default_factory=list)
    authority: str = "informational"
    clip_plan: Optional[list[dict]] = None
    experimental: bool = False


def gap_words(ms: int) -> str:
    tenths = int(round(ms / 100.0))
    if tenths < 10:
        count = max(1, tenths)
        unit = "tenth" if count == 1 else "tenths"
        return f"{_ONES[count]} {unit}"
    seconds = ms / 1000.0
    if seconds < 10:
        return f"{seconds:.1f} seconds"
    return f"{int(round(seconds))} seconds"


def gap_seconds(ms: int) -> float:
    seconds = ms / 1000.0
    if seconds >= 10:
        return float(int(round(seconds)))
    return round(seconds, 1)


def _finished(intent: str) -> Answer:
    return Answer("The session is not live.", intent, ["session"], "unavailable")


def _entry_lap(ctx: RaceContext) -> Optional[int]:
    if ctx.completed_lap is None:
        return None
    return int(ctx.completed_lap) + 1


def _no_stop(ctx: RaceContext) -> bool:
    strategy = ctx.strategy or {}
    if not strategy.get("available"):
        return False
    reason = str(strategy.get("call_reason") or "")
    plan = str(strategy.get("plan") or "")
    return reason == "no_stop" or plan == "no stop"


def _operational_ready(ctx: RaceContext) -> bool:
    return ctx.decision_fresh and not ctx.finished


def _box_answer(ctx: RaceContext, intent: str) -> Answer:
    entry = _entry_lap(ctx)
    if entry is None:
        return Answer("The last strategy call is not current.", intent, ["phase5"], "unavailable")
    mandatory = str((ctx.strategy or {}).get("call_reason") or "") == "mandatory" or bool((ctx.strategy or {}).get("mandatory_stop"))
    text = f"Box at the end of lap {entry}."
    if mandatory:
        text = f"{text} Mandatory stop."
    text = f"{text} {box_reminder(ctx.strategy, urgent=bool(ctx.repairs) or mandatory)}"
    plan = None
    if ctx.live_lap == entry:
        plan = [{"message": "PIT_002"}]
    return Answer(text, intent, ["phase5"], "operational", plan)


def _stay_answer(ctx: RaceContext, intent: str) -> Answer:
    if _no_stop(ctx):
        return Answer("No stop needed. Stay out.", intent, ["phase5"], "operational")
    return Answer("Stay out.", intent, ["phase5"], "operational")


def _strategy_gate(ctx: RaceContext, intent: str) -> Optional[Answer]:
    if ctx.finished:
        return _finished(intent)
    if not _operational_ready(ctx):
        return Answer("The last strategy call is not current.", intent, ["phase5"], "unavailable")
    phase = ctx.track_phase
    if phase in ("sc", "vsc", "red") and ctx.action not in ("BOX", "STAY_OUT"):
        return Answer(_TRACK[phase] + " Stand by.", intent, ["race_control", "phase5"], "operational")
    return None


def _tyres(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("TYRE_STATUS")
    if ctx.tyre_wear is None and ctx.tyre_age is None and ctx.wear_delta is None:
        return Answer("No tyre figure yet.", "TYRE_STATUS", ["missing"], "unavailable")
    stable = ctx.wear_delta is not None and abs(ctx.wear_delta) < 1.5 and (ctx.tyre_wear is None or ctx.tyre_wear < 40)
    if stable:
        return Answer("Tyres look stable. Degradation is under control.", "TYRE_STATUS", ["live_udp", "phase5"], "informational")
    if ctx.tyre_wear is not None and ctx.tyre_wear >= 70:
        return Answer("Tyre wear is high.", "TYRE_STATUS", ["live_udp"], "informational")
    return Answer("Tyre wear is manageable.", "TYRE_STATUS", ["live_udp"], "informational")


def _tyre_life(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("TYRE_LIFE")
    if ctx.tyre_life is None or ctx.tyre_life_source != "phase5_forecast":
        return Answer("No tyre-life estimate from the model.", "TYRE_LIFE", ["missing"], "unavailable")
    return Answer(
        f"Estimated life is another {int(ctx.tyre_life)} laps.",
        "TYRE_LIFE",
        ["phase5_forecast"],
        "informational",
    )


def _fuel(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("FUEL_STATUS")
    if ctx.fuel_margin is not None and ctx.fuel_margin < 0:
        text = f"Fuel is short by {abs(ctx.fuel_margin):.1f} laps."
        source = "phase5_forecast" if ctx.fuel_source != "live_udp" else "live_udp"
        if ctx.fuel_source != "live_udp":
            text = f"Fuel forecast is short by {abs(ctx.fuel_margin):.1f} laps."
        return Answer(text, "FUEL_STATUS", [source], "informational")
    if ctx.fuel_source == "phase5_forecast" and ctx.fuel_margin is not None and ctx.fuel_margin >= 0:
        return Answer("Fuel forecast is on target.", "FUEL_STATUS", ["phase5_forecast"], "informational")
    if ctx.fuel_source == "live_udp" and ctx.fuel_laps is not None:
        if ctx.fuel_margin is not None and ctx.fuel_margin >= 0:
            return Answer("Fuel is on target.", "FUEL_STATUS", ["live_udp", "phase5_forecast"], "informational")
        shown = int(ctx.fuel_laps) if float(ctx.fuel_laps).is_integer() else round(ctx.fuel_laps, 1)
        return Answer(f"Fuel for {shown} laps.", "FUEL_STATUS", ["live_udp"], "informational")
    return Answer("No reliable fuel figure.", "FUEL_STATUS", ["missing"], "unavailable")


def _gap(ctx: RaceContext, fact, intent: str, label: str) -> Answer:
    if ctx.finished:
        return _finished(intent)
    if fact.source == "leading":
        return Answer("You are leading. No car ahead.", intent, ["live_udp"], "informational")
    if fact.source == "none":
        return Answer("No car behind.", intent, ["live_udp"], "informational")
    if fact.source == "different_lap":
        side = "ahead" if "AHEAD" in intent or intent == "CAR_AHEAD" else "behind"
        return Answer(f"Stand by. The car {side} is not on the same lap.", intent, ["live_udp"], "unavailable")
    if fact.source != GAP_OBSERVED or fact.ms is None or fact.ms <= 0:
        text = "Stand by. No reliable gap available."
        return Answer(text, intent, [fact.source or "missing"], "unavailable")
    words = gap_words(fact.ms)
    plan = [{"template": "GAP_AHEAD" if label == "ahead" else "GAP_BEHIND", "values": {"gap": gap_seconds(fact.ms)}}]
    return Answer(f"Gap {label}, {words}.", intent, ["live_udp"], "informational", plan)


def _car(ctx: RaceContext, fact, intent: str, side: str) -> Answer:
    if ctx.finished:
        return _finished(intent)
    if fact.source == "leading":
        return Answer("You are leading. No car ahead.", intent, ["live_udp"], "informational")
    if fact.source == "none":
        return Answer("No car behind.", intent, ["live_udp"], "informational")
    if fact.source in ("estimated_from_distance", "stale", "missing", "different_lap") or fact.position is None:
        if fact.source == "different_lap":
            return Answer(f"Stand by. The car {side} is not on the same lap.", intent, ["live_udp"], "unavailable")
        return Answer("Stand by. No reliable gap available.", intent, [fact.source or "missing"], "unavailable")
    if fact.name:
        return Answer(f"{fact.name} is {side}, P{fact.position}.", intent, ["live_udp"], "informational")
    return Answer(f"The car {side} is P{fact.position}.", intent, ["live_udp"], "informational")


def _position(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("CURRENT_POSITION")
    if ctx.position_source == GAP_OBSERVED and ctx.position:
        return Answer(f"P{ctx.position}.", "CURRENT_POSITION", ["live_udp"], "informational")
    if ctx.position_source == "phase5_brief" and ctx.position:
        return Answer(f"P{ctx.position} as of the last completed lap.", "CURRENT_POSITION", ["phase5"], "informational")
    return Answer("No reliable position.", "CURRENT_POSITION", ["missing"], "unavailable")


def _window(ctx: RaceContext) -> Answer:
    gated = _strategy_gate(ctx, "PIT_WINDOW")
    if gated is not None:
        return gated
    if ctx.action == "BOX":
        return _box_answer(ctx, "PIT_WINDOW")
    if _no_stop(ctx):
        return Answer("No stop needed. Stay out.", "PIT_WINDOW", ["phase5"], "operational")
    window = (ctx.strategy or {}).get("pit_window") if isinstance((ctx.strategy or {}).get("pit_window"), dict) else {}
    first = window.get("first_lap")
    last = window.get("last_lap")
    try:
        first_i = int(first)
    except (TypeError, ValueError):
        return Answer("No current pit window.", "PIT_WINDOW", ["phase5"], "unavailable")
    plan = [{"template": "PIT_WINDOW_OPENS", "values": {"lap": first_i}}]
    if last is not None and int(last) != first_i:
        return Answer(f"Current pit window is laps {first_i} to {int(last)}.", "PIT_WINDOW", ["phase5"], "operational", plan)
    return Answer(f"Current pit window opens on lap {first_i}.", "PIT_WINDOW", ["phase5"], "operational", plan)


def _should_box(ctx: RaceContext) -> Answer:
    gated = _strategy_gate(ctx, "SHOULD_BOX")
    if gated is not None:
        return gated
    if ctx.action == "BOX":
        return _box_answer(ctx, "SHOULD_BOX")
    if ctx.action == "STAY_OUT":
        return _stay_answer(ctx, "SHOULD_BOX")
    return Answer("No current call. Stand by.", "SHOULD_BOX", ["phase5"], "operational")


def _current_strategy(ctx: RaceContext) -> Answer:
    gated = _strategy_gate(ctx, "CURRENT_STRATEGY")
    if gated is not None:
        return gated
    if ctx.action == "BOX":
        boxed = _box_answer(ctx, "CURRENT_STRATEGY")
        plan = (ctx.strategy or {}).get("plan")
        if plan and plan != "no stop":
            boxed.text = f"{boxed.text} Plan is {plan}."
        return boxed
    if _no_stop(ctx):
        return Answer("No stop needed. Stay out.", "CURRENT_STRATEGY", ["phase5"], "operational")
    plan = (ctx.strategy or {}).get("plan")
    if (ctx.strategy or {}).get("available") and plan:
        text = f"Plan is {plan}."
        if ctx.action == "STAY_OUT":
            text = f"Stay out. {text}"
        return Answer(text, "CURRENT_STRATEGY", ["phase5"], "operational")
    if ctx.action == "STAY_OUT":
        return Answer("Stay out.", "CURRENT_STRATEGY", ["phase5"], "operational")
    return Answer("No current strategy call.", "CURRENT_STRATEGY", ["phase5"], "unavailable")


def _shadow_blocked(ctx: RaceContext, intent: str) -> Optional[Answer]:
    if ctx.finished:
        return _finished(intent)
    if ctx.shadow_state in ("missing", "stale", "other_session") or ctx.shadow_strategy is None:
        if intent == "PIT_REJOIN":
            return Answer("Not enough data for a rejoin estimate.", intent, ["phase8"], "unavailable", experimental=True)
        return Answer("Not enough data for a reliable undercut call.", intent, ["phase8"], "unavailable", experimental=True)
    return None


def _traffic_high(ctx: RaceContext) -> bool:
    kinds = []
    if isinstance(ctx.shadow_rejoin, dict) and ctx.shadow_rejoin.get("traffic_risk"):
        kinds.append(str(ctx.shadow_rejoin.get("traffic_risk")))
    candidates = (ctx.shadow_strategy or {}).get("candidates") or []
    for row in candidates:
        if isinstance(row, dict) and row.get("traffic_risk"):
            kinds.append(str(row.get("traffic_risk")))
    return any(kind in _HIGH_TRAFFIC for kind in kinds)


def _undercut(ctx: RaceContext, over: bool) -> Answer:
    intent = "OVERCUT_OPPORTUNITY" if over else "UNDERCUT_OPPORTUNITY"
    blocked = _shadow_blocked(ctx, intent)
    if blocked is not None:
        if over and blocked.text.startswith("Not enough data for a reliable undercut"):
            blocked = Answer("Not enough data for a reliable overcut call.", intent, blocked.sources, "unavailable", experimental=True)
        return blocked
    recommendation = str((ctx.shadow_strategy or {}).get("recommendation") or "")
    wanted = "overcut_opportunity" if over else "undercut_opportunity"
    name = "Overcut" if over else "Undercut"
    if recommendation in ("insufficient_evidence", "not_eligible", "", "None"):
        return Answer(f"Not enough data for a reliable {name.lower()} call.", intent, ["phase8_4"], "unavailable", experimental=True)
    if recommendation != wanted:
        return Answer(
            f"The shadow model does not show an {name.lower()}. Not a pit call.",
            intent,
            ["phase8_4"],
            "experimental",
            experimental=True,
        )
    if _traffic_high(ctx):
        return Answer(
            f"{name} looks marginal. Traffic risk is high. Shadow estimate only. Not a pit call.",
            intent,
            ["phase8_4"],
            "experimental",
            experimental=True,
        )
    return Answer(
        f"{name} looks possible on the shadow model. It is not a pit call.",
        intent,
        ["phase8_4"],
        "experimental",
        experimental=True,
    )


def _rejoin(ctx: RaceContext) -> Answer:
    blocked = _shadow_blocked(ctx, "PIT_REJOIN")
    if blocked is not None and ctx.shadow_rejoin is None:
        return blocked
    if ctx.finished:
        return _finished("PIT_REJOIN")
    rejoin = ctx.shadow_rejoin or {}
    if ctx.shadow_state in ("missing", "other_session", "stale"):
        return Answer("Not enough data for a rejoin estimate.", "PIT_REJOIN", ["phase8_3"], "unavailable", experimental=True)
    position = rejoin.get("predicted_rejoin_position")
    if rejoin.get("status") != "ok" or position is None:
        return Answer("Not enough data for a rejoin estimate.", "PIT_REJOIN", ["phase8_3"], "unavailable", experimental=True)
    fallback = rejoin.get("evidence_quality") == "measured_gaps_fallback_pit_loss" or rejoin.get("pit_loss_reliability") in (None, "fallback")
    if fallback:
        text = f"Estimated pit exit is P{int(position)}. Pit loss is a fallback, so that place is not verified."
    else:
        text = f"Estimated pit exit is P{int(position)}. Shadow estimate, not a verified result."
    return Answer(text, "PIT_REJOIN", ["phase8_3"], "experimental", experimental=True)


def _laps(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("RACE_LAPS_REMAINING")
    total = ctx.total_laps
    if total is None:
        return Answer("No lap count available.", "RACE_LAPS_REMAINING", ["missing"], "unavailable")
    if ctx.live_lap is not None:
        remaining = total - ctx.live_lap + 1
        source = "live_udp"
    elif ctx.completed_lap is not None:
        remaining = total - ctx.completed_lap
        source = "phase5"
    else:
        return Answer("No lap count available.", "RACE_LAPS_REMAINING", ["missing"], "unavailable")
    if remaining <= 1 and ctx.live_lap == total:
        return Answer("This is the last lap.", "RACE_LAPS_REMAINING", [source], "informational")
    if remaining < 1:
        return Answer("No lap count available.", "RACE_LAPS_REMAINING", ["missing"], "unavailable")
    plan = [{"template": "LAPS_REMAINING", "values": {"laps": int(remaining)}}]
    return Answer(f"{int(remaining)} laps remaining.", "RACE_LAPS_REMAINING", [source], "informational", plan)


def _damage(ctx: RaceContext, question: str) -> Answer:
    if ctx.finished:
        return _finished("DAMAGE_STATUS")
    q = question.lower()
    rows = []
    for key, label in _DAMAGE:
        try:
            value = int(ctx.damage.get(key))
        except (TypeError, ValueError):
            continue
        if "front wing" in q and key != "front_wing_damage":
            continue
        if value > 0:
            rows.append(f"{label} {value} percent.")
    drs = ctx.damage.get("drs_fault")
    try:
        drs_on = int(drs) > 0
    except (TypeError, ValueError):
        drs_on = False
    if drs_on and "front wing" not in q:
        rows.append("DRS fault.")
    if not rows:
        if not ctx.damage:
            return Answer("No damage reported.", "DAMAGE_STATUS", ["missing"], "unavailable")
        return Answer("No damage reported.", "DAMAGE_STATUS", ["live_udp"], "informational")
    return Answer(" ".join(rows), "DAMAGE_STATUS", ["live_udp"], "informational")


def _weather_block(ctx: RaceContext) -> dict:
    return ctx.weather if isinstance(ctx.weather, dict) else {}


def _forecast_unavailable(intent: str) -> Answer:
    return Answer("Forecast is unavailable. Stand by.", intent, ["missing"], "unavailable")


def _current_weather(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("CURRENT_WEATHER")
    snap = _weather_block(ctx)
    if snap.get("freshness_status") == "stale":
        return Answer("Forecast is unavailable. Stand by.", "CURRENT_WEATHER", ["stale"], "unavailable")
    name = snap.get("current_weather")
    track = snap.get("track_temperature_c")
    if not name and track is None:
        if ctx.weather_code is not None and ctx.weather_code in (0, 1, 2, 3, 4, 5):
            return _weather(ctx)
        return Answer("No weather figure.", "CURRENT_WEATHER", ["missing"], "unavailable")
    parts = []
    if name:
        parts.append(f"{name}.")
    if track is not None:
        parts.append(f"Track {int(track)} degrees.")
    return Answer(" ".join(parts), "CURRENT_WEATHER", ["live_udp"], "informational")


def _forecast(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("WEATHER_FORECAST")
    snap = _weather_block(ctx)
    if snap.get("freshness_status") in ("stale", "unclocked") or not snap.get("forecast_samples"):
        return _forecast_unavailable("WEATHER_FORECAST")
    sample = snap["forecast_samples"][0]
    wet = next((row for row in snap["forecast_samples"] if row.get("wet")), None)
    target = wet or sample
    minutes = target.get("minutes_ahead")
    condition = target.get("weather_condition")
    rain = target.get("rain_percentage")
    if wet is None and (rain in (None, 0)):
        return Answer("No rain in the available forecast.", "WEATHER_FORECAST", ["live_udp"], "informational")
    bits = [f"{condition} forecast around {int(minutes)} minutes."]
    if rain is not None:
        bits.append(f"The forecast shows {int(rain)} percent rain.")
    if snap.get("forecast_accuracy") == "game_marks_approximate":
        bits.append("The game marks the forecast as approximate.")
    return Answer(" ".join(bits), "WEATHER_FORECAST", ["live_udp"], "informational")


def _rain_eta(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("RAIN_ETA")
    snap = _weather_block(ctx)
    if snap.get("freshness_status") in ("stale", "unclocked"):
        return _forecast_unavailable("RAIN_ETA")
    wet = next((row for row in snap.get("forecast_samples") or [] if row.get("wet")), None)
    if wet is None:
        return Answer("No wet sample in the available forecast.", "RAIN_ETA", ["live_udp"], "informational")
    return Answer(
        f"{wet['weather_condition']} around {int(wet['minutes_ahead'])} minutes. That is the forecast offset, not a measured start time.",
        "RAIN_ETA",
        ["live_udp"],
        "informational",
    )


def _rain_probability(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("RAIN_PROBABILITY")
    snap = _weather_block(ctx)
    if snap.get("freshness_status") in ("stale", "unclocked"):
        return _forecast_unavailable("RAIN_PROBABILITY")
    hinted = next(
        (row for row in snap.get("forecast_samples") or [] if isinstance(row.get("rain_percentage"), int) and row["rain_percentage"] > 0),
        None,
    )
    if hinted is None:
        return Answer("No rain percentage in the available forecast.", "RAIN_PROBABILITY", ["live_udp"], "informational")
    return Answer(
        f"The forecast shows {int(hinted['rain_percentage'])} percent rain around {int(hinted['minutes_ahead'])} minutes. That is the game's figure, not a measured probability.",
        "RAIN_PROBABILITY",
        ["live_udp"],
        "informational",
    )


def _track_temp(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("TRACK_TEMPERATURE")
    snap = _weather_block(ctx)
    if snap.get("freshness_status") == "stale" or snap.get("track_temperature_c") is None:
        return Answer("No track temperature.", "TRACK_TEMPERATURE", ["missing"], "unavailable")
    return Answer(f"Track temperature is {int(snap['track_temperature_c'])} degrees.", "TRACK_TEMPERATURE", ["live_udp"], "informational")


def _air_temp(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("AIR_TEMPERATURE")
    snap = _weather_block(ctx)
    if snap.get("freshness_status") == "stale" or snap.get("air_temperature_c") is None:
        return Answer("No air temperature.", "AIR_TEMPERATURE", ["missing"], "unavailable")
    return Answer(f"Air temperature is {int(snap['air_temperature_c'])} degrees.", "AIR_TEMPERATURE", ["live_udp"], "informational")


def _rain_before_pit(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("RAIN_BEFORE_PIT")
    shadow = (_weather_block(ctx).get("shadow") or {}) if isinstance(_weather_block(ctx).get("shadow"), dict) else {}
    risk = shadow.get("pit_window_weather_risk")
    if risk == "wet_sample_before_planned_stop":
        return Answer(
            "A wet forecast sample sits before the planned stop. This is a shadow reading, not a pit call.",
            "RAIN_BEFORE_PIT",
            ["phase8_weather", "phase5"],
            "experimental",
            experimental=True,
        )
    if risk == "wet_sample_after_planned_stop":
        return Answer("The wet sample is after the planned stop. Phase 5 is unchanged.", "RAIN_BEFORE_PIT", ["phase8_weather", "phase5"], "experimental", experimental=True)
    if risk == "no_rain_in_forecast":
        return Answer("No rain in the available forecast before the stop.", "RAIN_BEFORE_PIT", ["live_udp"], "informational")
    return Answer("Not enough forecast to place rain against the pit window.", "RAIN_BEFORE_PIT", ["missing"], "unavailable", experimental=True)


def _weather_strategy(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("WEATHER_STRATEGY")
    shadow = (_weather_block(ctx).get("shadow") or {}) if isinstance(_weather_block(ctx).get("shadow"), dict) else {}
    label = shadow.get("recommended_scenario_shadow")
    if label in (None, "insufficient_evidence"):
        return Answer(
            "Not enough weather evidence for a strategy call. Phase 5 is unchanged.",
            "WEATHER_STRATEGY",
            ["missing"],
            "unavailable",
            experimental=True,
        )
    sentences = {
        "continue_dry_strategy": "Shadow reading keeps the dry plan. This is not a pit call.",
        "extend_stint_for_weather": "Shadow reading would look at extending. Crossover grip is not measured. This is not a pit call.",
        "monitor_weather": "Shadow reading is to keep watching the forecast. This is not a pit call.",
        "consider_intermediates": "Intermediates are not confirmed faster. This is not a pit call.",
        "consider_full_wets": "Full wets are not confirmed. This is not a pit call.",
        "consider_early_stop": "An earlier stop is not confirmed. This is not a pit call.",
    }
    return Answer(sentences.get(str(label), "Forecast is uncertain. Phase 5 is unchanged."), "WEATHER_STRATEGY", ["phase8_weather"], "experimental", experimental=True)


def _next_compound(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("NEXT_COMPOUND")
    if not _operational_ready(ctx):
        return Answer("The last strategy call is not current.", "NEXT_COMPOUND", ["phase5"], "unavailable")
    name = visual_tyre_name(ctx.strategy)
    if name:
        return Answer(f"The operational plan names {name.lower()}. Check the MFD. I cannot see the selection.", "NEXT_COMPOUND", ["phase5"], "operational")
    return Answer("No operational tyre target. I cannot see the MFD selection.", "NEXT_COMPOUND", ["phase5"], "unavailable")


def _mfd(ctx: RaceContext) -> Answer:
    return Answer(
        "I can't verify the MFD selection. Check the tyres and confirm the stop.",
        "MFD_STATUS",
        ["unavailable"],
        "unavailable",
    )


def _weather(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("WEATHER_STATUS")
    sentence = _WEATHER.get(ctx.weather_code) if ctx.weather_code is not None else None
    if sentence is None and ctx.rain_percentage is None and ctx.track_temperature is None:
        return Answer("No weather figure.", "WEATHER_STATUS", ["missing"], "unavailable")
    parts = [sentence] if sentence else []
    if ctx.track_temperature is not None:
        parts.append(f"Track {ctx.track_temperature} degrees.")
    if ctx.rain_percentage is not None:
        parts.append(f"Rain chance {ctx.rain_percentage} percent.")
    return Answer(" ".join(parts), "WEATHER_STATUS", ["live_udp"], "informational")


def _race_control(ctx: RaceContext) -> Answer:
    phase = ctx.safety_car or ctx.track_phase
    if phase in _TRACK:
        return Answer(_TRACK[phase], "RACE_CONTROL", ["live_udp" if ctx.safety_car else "phase5"], "informational")
    return Answer("No safety car or flag called.", "RACE_CONTROL", ["missing"], "unavailable")


def answer(intent: str, ctx: RaceContext, question: str = "") -> Answer:
    if intent == "TYRE_STATUS":
        return _tyres(ctx)
    if intent == "TYRE_LIFE":
        return _tyre_life(ctx)
    if intent == "FUEL_STATUS":
        return _fuel(ctx)
    if intent == "GAP_AHEAD":
        return _gap(ctx, ctx.gap_ahead, "GAP_AHEAD", "ahead")
    if intent == "GAP_BEHIND":
        return _gap(ctx, ctx.gap_behind, "GAP_BEHIND", "behind")
    if intent == "CAR_AHEAD":
        return _car(ctx, ctx.gap_ahead, "CAR_AHEAD", "ahead")
    if intent == "CAR_BEHIND":
        return _car(ctx, ctx.gap_behind, "CAR_BEHIND", "behind")
    if intent == "CURRENT_POSITION":
        return _position(ctx)
    if intent == "PIT_WINDOW":
        return _window(ctx)
    if intent == "SHOULD_BOX":
        return _should_box(ctx)
    if intent == "CURRENT_STRATEGY":
        return _current_strategy(ctx)
    if intent == "UNDERCUT_OPPORTUNITY":
        return _undercut(ctx, False)
    if intent == "OVERCUT_OPPORTUNITY":
        return _undercut(ctx, True)
    if intent == "PIT_REJOIN":
        return _rejoin(ctx)
    if intent == "RACE_LAPS_REMAINING":
        return _laps(ctx)
    if intent == "DAMAGE_STATUS":
        return _damage(ctx, question)
    if intent == "WEATHER_STATUS" or intent == "CURRENT_WEATHER":
        return _current_weather(ctx)
    if intent == "WEATHER_FORECAST":
        return _forecast(ctx)
    if intent == "RAIN_ETA":
        return _rain_eta(ctx)
    if intent == "RAIN_PROBABILITY":
        return _rain_probability(ctx)
    if intent == "TRACK_TEMPERATURE":
        return _track_temp(ctx)
    if intent == "AIR_TEMPERATURE":
        return _air_temp(ctx)
    if intent == "RAIN_BEFORE_PIT":
        return _rain_before_pit(ctx)
    if intent == "WEATHER_STRATEGY":
        return _weather_strategy(ctx)
    if intent == "NEXT_COMPOUND":
        return _next_compound(ctx)
    if intent == "MFD_STATUS":
        return _mfd(ctx)
    if intent == "RACE_CONTROL":
        return _race_control(ctx)
    if intent == "REPEAT_LAST_MESSAGE":
        if ctx.last_message:
            return Answer(ctx.last_message, "REPEAT_LAST_MESSAGE", ["last_message"], "informational")
        return Answer("Nothing to repeat.", "REPEAT_LAST_MESSAGE", ["missing"], "unavailable")
    return Answer("Stand by. Say that again.", "UNKNOWN_INTENT", ["none"], "unavailable")


def answer_text(question: str, ctx: RaceContext) -> Answer:
    return answer(classify(question), ctx, question)
