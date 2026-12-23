"""Telemetry-grounded answers.

Phase 5 is the only operational pit authority. Phase 8 shadow results are
spoken as estimates. A missing number is refused rather than filled in.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from telemetry.opponent_field import GAP_OBSERVED
from telemetry.driver_tyre_speech import (
    actual_from_c_label,
    driver_compound_name,
    driver_facing_plan_line,
    driver_plan_text,
    is_driver_c_token,
)
from telemetry.pit_instruction import box_reminder, visual_tyre_name
from telemetry.voice_talkback.context import RaceContext
from telemetry.strategy_stops import live_lap_from, upcoming_stops
from telemetry.voice_talkback.counterfactual import speak_plan, speak_proposal
from telemetry.voice_talkback.intents import classify
from telemetry.voice_talkback.understand import Understanding, understand

_ONES = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_HIGH_TRAFFIC = frozenset({"close_group", "pit_train", "close_traffic", "slower_traffic"})


def _num(value: object) -> Optional[float]:
    try:
        if value is None:
            return None
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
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
    details: dict = field(default_factory=dict)


def gap_words(ms: int) -> str:
    tenths = int(round(ms / 100.0))
    if tenths < 10:
        count = max(1, tenths)
        unit = "tenth" if count == 1 else "tenths"
        return f"{_ONES[count]} {unit}"
    seconds = ms / 1000.0
    if seconds < 10:
        return f"{seconds:.1f} seconds"
    if abs(seconds - round(seconds)) >= 0.05:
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


_STRATEGY_READ_ONLY = frozenset(
    {
        "CURRENT_STRATEGY",
        "NEXT_PLANNED_STOP",
        "PIT_WINDOW",
        "STOP_COUNT",
        "WHY_STOPS",
        "STOP_COMPARE",
        "PIT_REJOIN",
        "DRIVER_PIT_INTENT",
        "TYRE_CHOICE_NOW",
        "PIT_PROPOSAL",
        "PIT_PLAN_CONFIRM",
        "PIT_PLAN_REJECT",
        "PLAYER_PACE",
        "PLAYER_LAP_HISTORY",
        "GAP_LEADER",
        "GAP_AHEAD",
        "GAP_BEHIND",
        "GAP_TREND",
        "GAP_TARGET",
        "TARGET_LAP_TIME",
        "RIVAL_LAP_DELTA",
        "OPPONENT_LAP",
        "FULL_UPDATE",
    }
)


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
    if intent not in _STRATEGY_READ_ONLY and not _operational_ready(ctx):
        return Answer("The last strategy call is not current.", intent, ["phase5"], "unavailable")
    phase = ctx.track_phase
    if phase in ("sc", "vsc", "red") and ctx.action not in ("BOX", "STAY_OUT"):
        return Answer(_TRACK[phase] + " Stand by.", intent, ["race_control", "phase5"], "operational")
    return None


def _tyres(ctx: RaceContext, question: str = "") -> Answer:
    if ctx.finished:
        return _finished("TYRE_STATUS")
    folded = str(question or "").lower()
    telem = ctx.telemetry_snapshot if isinstance(ctx.telemetry_snapshot, dict) else {}
    td = telem.get("tyre_data") if isinstance(telem.get("tyre_data"), dict) else {}
    if re.search(r"\brear.?left\b|\brear left\b", folded):
        rl = _num(td.get("tyre_wear_rl"))
        if rl is not None:
            return Answer(f"Rear-left wear about {int(rl)}%.", "TYRE_STATUS", ["live_udp"], "informational")
    if re.search(r"\blaps on hards?\b", folded) and ctx.tyre_age is not None:
        return Answer(
            f"{int(ctx.tyre_age)} laps on these hards.",
            "TYRE_STATUS",
            ["live_udp"],
            "informational",
        )
    if ctx.tyre_wear is None and ctx.tyre_age is None and ctx.wear_delta is None:
        return Answer("No tyre figure yet.", "TYRE_STATUS", ["missing"], "unavailable")
    stable = ctx.wear_delta is not None and abs(ctx.wear_delta) < 1.5 and (ctx.tyre_wear is None or ctx.tyre_wear < 40)
    if re.search(r"\b(define|what does manageable mean|losing.*per lap)\b", folded):
        parts: list[str] = []
        if ctx.tyre_wear is not None:
            parts.append(f"Wear is about {int(ctx.tyre_wear)} percent.")
        if ctx.tyre_age is not None:
            parts.append(f"Tyre age {int(ctx.tyre_age)} laps.")
        if ctx.wear_delta is not None:
            parts.append(f"Wear rate about {float(ctx.wear_delta):.1f} percent per lap.")
        if ctx.tyre_life is not None:
            parts.append(f"Forecast life about {int(ctx.tyre_life)} laps.")
        if parts:
            return Answer(
                " ".join(parts),
                "TYRE_STATUS",
                ["live_udp", "phase5"],
                "informational",
            )
    if stable:
        return Answer("Tyres look stable. Degradation is under control.", "TYRE_STATUS", ["live_udp", "phase5"], "informational")
    if ctx.tyre_wear is not None and ctx.tyre_wear >= 70:
        return Answer("Tyre wear is high.", "TYRE_STATUS", ["live_udp"], "informational")
    wear_bit = f" about {int(ctx.tyre_wear)} percent" if ctx.tyre_wear is not None else ""
    return Answer(f"Tyre wear is manageable{wear_bit}.", "TYRE_STATUS", ["live_udp"], "informational")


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
    if ctx.fuel_source == "live_udp" and ctx.fuel_surplus_laps is not None:
        surplus = float(ctx.fuel_surplus_laps)
        if surplus < 0:
            shown = int(abs(surplus)) if surplus == int(surplus) else round(abs(surplus), 1)
            return Answer(
                f"Fuel is short by {shown} laps on the distance.",
                "FUEL_STATUS",
                ["live_udp"],
                "informational",
            )
        if ctx.fuel_margin is not None and ctx.fuel_margin >= 0:
            return Answer("Fuel is on target.", "FUEL_STATUS", ["live_udp", "phase5_forecast"], "informational")
        shown = int(surplus) if surplus == int(surplus) else round(surplus, 1)
        return Answer(f"Plus {shown} laps over the distance.", "FUEL_STATUS", ["live_udp"], "informational")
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
    if label == "ahead":
        text = f"Car ahead is {words}."
    else:
        text = f"Car behind is {words}."
    return Answer(text, intent, ["live_udp"], "informational", plan)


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
    nested = window.get("window") if isinstance(window.get("window"), dict) else None
    if first is None and nested is not None:
        first = nested.get("first_lap") or nested.get("target_lap")
        if last is None:
            last = nested.get("last_lap")
    try:
        first_i = int(first)
    except (TypeError, ValueError):
        stops = upcoming_stops((ctx.strategy or {}).get("stops"), live_lap_from({"live_lap": ctx.live_lap, "lap": ctx.completed_lap}))
        if isinstance(stops, list) and stops:
            try:
                first_i = int(stops[0].get("lap"))
            except (TypeError, ValueError, AttributeError):
                return Answer("No current pit window.", "PIT_WINDOW", ["phase5"], "unavailable")
            plan = [{"template": "PIT_WINDOW_OPENS", "values": {"lap": first_i}}]
            return Answer(
                f"Plan stops on lap {first_i}.",
                "PIT_WINDOW",
                ["phase5"],
                "operational",
                plan,
            )
        plan_text = str((ctx.strategy or {}).get("plan") or "")
        match = re.search(r"\blap\s+(\d+)\b", plan_text, re.I)
        if match:
            first_i = int(match.group(1))
            plan = [{"template": "PIT_WINDOW_OPENS", "values": {"lap": first_i}}]
            return Answer(
                f"Plan stops on lap {first_i}.",
                "PIT_WINDOW",
                ["phase5"],
                "operational",
                plan,
            )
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


def _next_planned_stop(ctx: RaceContext) -> Answer:
    live = int(getattr(ctx, "live_lap", None) or getattr(ctx, "completed_lap", None) or 0)
    stops = (ctx.strategy or {}).get("stops") if isinstance((ctx.strategy or {}).get("stops"), list) else []
    if not stops:
        plan = str((ctx.strategy or {}).get("plan") or "")
        match = re.search(r"\blap\s+(\d+)\b", plan, re.I)
        if match and int(match.group(1)) > live:
            return Answer(
                f"Next planned stop is lap {int(match.group(1))}.",
                "NEXT_PLANNED_STOP",
                ["phase5"],
                "operational",
            )
        return Answer("No further stops in the current plan.", "NEXT_PLANNED_STOP", ["phase5"], "unavailable")
    future = []
    for stop in stops:
        if not isinstance(stop, dict):
            continue
        try:
            lap = int(stop["lap"])
        except (KeyError, TypeError, ValueError):
            continue
        if lap > live:
            future.append(lap)
    if not future:
        return Answer("No further stops in the current plan.", "NEXT_PLANNED_STOP", ["phase5"], "operational")
    next_lap = min(future)
    return Answer(
        f"Next planned stop is lap {next_lap}.",
        "NEXT_PLANNED_STOP",
        ["phase5"],
        "operational",
    )


def _talk_control(ctx: RaceContext, question: str) -> Answer:
    from telemetry.radio_talk_controls import MODE_CRITICAL_ONLY, MODE_NORMAL, MODE_QUIET_LAP, apply_mode, parse_talk_control
    from telemetry.race_brief import read_brief, write_brief

    mode = parse_talk_control(question)
    if mode is None:
        return Answer("Copy.", "TALK_CONTROL", ["driver_controls"], "informational")
    brief = read_brief(session_uid=ctx.session_uid)
    live = getattr(ctx, "live_lap", None) or getattr(ctx, "completed_lap", None)
    updated = apply_mode(brief, mode, live_lap=live)
    write_brief(updated)
    if mode == MODE_QUIET_LAP:
        text = "Quiet this lap. Critical calls still come through."
    elif mode == MODE_CRITICAL_ONLY:
        text = "Only critical calls until you say normal radio."
    elif mode == MODE_NORMAL:
        text = "Normal radio."
    else:
        text = "Copy."
    return Answer(text, "TALK_CONTROL", ["driver_controls"], "informational")


def _spoken_compound(name: Any, strategy: Optional[dict]) -> Optional[str]:
    if name is None:
        return None
    raw = str(name).strip()
    if not raw:
        return None
    labels = None
    if isinstance(strategy, dict):
        basis = strategy.get("cost_basis") if isinstance(strategy.get("cost_basis"), dict) else {}
        labels = basis.get("tyre_labels")
    actual = actual_from_c_label(raw)
    if actual is None:
        try:
            actual = int(raw)
        except (TypeError, ValueError):
            actual = None
    spoken = driver_compound_name(actual, labels=labels, strategy=strategy, style="speech") if actual is not None else None
    if spoken:
        return spoken
    if is_driver_c_token(raw):
        return None
    low = raw.lower().rstrip("s")
    if low in ("soft", "medium", "hard", "inter", "wet"):
        return low + ("s" if low in ("soft", "medium", "hard", "inter") else "")
    return raw.lower() if not is_driver_c_token(raw.lower()) else None


def _driver_plan_line(strategy: Optional[dict], *, live_lap: Optional[int] = None) -> str:
    if not isinstance(strategy, dict):
        return ""
    if live_lap is not None:
        upcoming = upcoming_stops(strategy.get("stops"), int(live_lap))
        if upcoming:
            line = driver_plan_text({"stops": upcoming}, strategy=strategy)
            return line or ""
    plan = strategy.get("driver_plan") or strategy.get("plan")
    if not plan:
        return ""
    return driver_facing_plan_line(plan, strategy=strategy)


def _pit_plan_reject(ctx: RaceContext) -> Answer:
    from telemetry.voice_talkback.proposal_pending import clear_pending

    session_uid = getattr(ctx, "session_uid", None)
    clear_pending(session_uid)
    return Answer(
        "Copy, staying on the current plan.",
        "PIT_PLAN_REJECT",
        ["phase5"],
        "informational",
    )


def _pit_plan_confirm(ctx: RaceContext) -> Answer:
    from telemetry.voice_talkback.driver_intent import latest_driver_intent
    from telemetry.voice_talkback.driver_plan import persist_confirmed_counter_proposal
    from telemetry.voice_talkback.proposal_pending import clear_pending, get_pending

    session_uid = getattr(ctx, "session_uid", None)
    pending = get_pending(session_uid)
    if isinstance(pending, dict):
        laps = pending.get("pit_laps") if isinstance(pending.get("pit_laps"), list) else []
        if pending.get("two_stop") and len(laps) >= 2:
            text = f"Copy, switching to the two-stop plan: box laps {int(laps[0])} and {int(laps[1])}."
        elif pending.get("requested_lap") is not None:
            text = f"Copy, switching to the stop on lap {int(pending['requested_lap'])}."
        else:
            text = "Copy, switching to the confirmed plan."
        record = {
            **pending,
            "confirmation_text": "confirmed",
            "driver_text": pending.get("question") or "",
        }
        persist_confirmed_counter_proposal(session_uid, record)
        clear_pending(session_uid)
        return Answer(text, "PIT_PLAN_CONFIRM", ["driver_intent", "driver_plan"], "informational")

    row = latest_driver_intent(session_uid)
    if isinstance(row, dict):
        laps = row.get("pit_laps") if isinstance(row.get("pit_laps"), list) else []
        pit_lap = row.get("pit_lap")
        pf = row.get("plan_for_pit") if isinstance(row.get("plan_for_pit"), dict) else {}
        compound = (
            pf.get("requested_compound_name")
            or pf.get("recommended_compound_name")
            or row.get("compound")
        )
        spoken_compound = _spoken_compound(compound, ctx.strategy)
        if row.get("two_stop") and len(laps) >= 2:
            text = f"Copy, switching to the two-stop plan: box laps {int(laps[0])} and {int(laps[1])}."
            if spoken_compound:
                text = f"Copy, switching to the two-stop plan: box laps {int(laps[0])} and {int(laps[1])}, {spoken_compound}."
            return Answer(text, "PIT_PLAN_CONFIRM", ["driver_intent"], "informational")
        if pit_lap is not None:
            if spoken_compound:
                text = f"Copy. Stop lap {int(pit_lap)}, {spoken_compound}."
            else:
                text = f"Copy. Stop lap {int(pit_lap)}."
            return Answer(text, "PIT_PLAN_CONFIRM", ["driver_intent"], "informational")
    return Answer("Copy. Plan noted.", "PIT_PLAN_CONFIRM", ["driver_intent"], "informational")


def _current_strategy(ctx: RaceContext) -> Answer:
    gated = _strategy_gate(ctx, "CURRENT_STRATEGY")
    if gated is not None:
        return gated
    if ctx.action == "BOX":
        boxed = _box_answer(ctx, "CURRENT_STRATEGY")
        plan = _driver_plan_line(ctx.strategy)
        if plan and plan != "no stop":
            boxed.text = f"{boxed.text} Plan is {plan}."
        return boxed
    if _no_stop(ctx):
        return Answer("No stop needed. Stay out.", "CURRENT_STRATEGY", ["phase5"], "operational")
    plan = (ctx.strategy or {}).get("plan")
    live = live_lap_from({"live_lap": ctx.live_lap, "lap": ctx.completed_lap})
    stops = upcoming_stops((ctx.strategy or {}).get("stops"), live)
    if (ctx.strategy or {}).get("available") and plan:
        spoken_plan = speak_plan(plan, ctx.strategy, live_lap=live)
        driver_line = _driver_plan_line(ctx.strategy, live_lap=live)
        text = spoken_plan if spoken_plan else f"Plan is {driver_line or plan}."
        if not spoken_plan and stops and len(stops) == 1:
            try:
                next_lap = int(stops[0]["lap"])
            except (KeyError, TypeError, ValueError):
                next_lap = None
            if next_lap is not None and next_lap > live:
                text = f"The next stop is on lap {next_lap}."
        if isinstance(stops, list) and stops:
            words = {0: "zero", 1: "one", 2: "two", 3: "three", 4: "four"}
            count = len(stops)
            noun = "stop" if count == 1 else "stops"
            text = f"{text} That is {words.get(count, count)} {noun} remaining."
        if ctx.action == "STAY_OUT" and not spoken_plan.lower().startswith("stay"):
            text = f"Stay out. {text}"
        return Answer(text, "CURRENT_STRATEGY", ["phase5"], "operational")
    if ctx.action == "STAY_OUT":
        return Answer("Stay out.", "CURRENT_STRATEGY", ["phase5"], "operational")
    return Answer("No current strategy call.", "CURRENT_STRATEGY", ["phase5"], "unavailable")


def _shadow_blocked(ctx: RaceContext, intent: str) -> Optional[Answer]:
    if ctx.finished:
        return _finished(intent)
    if ctx.shadow_state == "stale":
        return Answer(
            "Shadow evidence is stale. Not a pit call.",
            intent,
            ["phase8"],
            "unavailable",
            experimental=True,
            details={"shadow_state": "stale", "advisory_label": "NOT_A_PIT_CALL", "lifecycle": {"reason": "stale_shadow", "label": "NOT_A_PIT_CALL", "operational_promoted": False}},
        )
    if ctx.shadow_state in ("missing", "other_session") or ctx.shadow_strategy is None:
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


def _undercut(ctx: RaceContext, over: bool, question: str = "") -> Answer:
    intent = "OVERCUT_OPPORTUNITY" if over else "UNDERCUT_OPPORTUNITY"
    folded = str(question or "").lower()
    if re.search(r"\b(verstappen|hamilton|leclerc|sainz|norris|stroll|russell|piastri|alonso)\b", folded):
        from telemetry.voice_talkback import race_answers

        return race_answers.answer_undercut_named(ctx, question, over=over)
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
    from telemetry.voice_talkback import race_answers

    return race_answers.answer_rejoin_traffic(ctx, "PIT_REJOIN")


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


def _wet_tyre_phrase(ctx: RaceContext, *, compound: Optional[str] = None) -> Optional[str]:
    crossover = ctx.strategy.get("wet_crossover") if isinstance(ctx.strategy, dict) else None
    decision = crossover.get("decision") if isinstance(crossover, dict) else None
    snap = _weather_block(ctx)
    wet = next((row for row in snap.get("forecast_samples") or [] if isinstance(row, dict) and row.get("wet")), None)
    target = None
    if isinstance(decision, dict):
        raw_name = decision.get("target_compound_name")
        name = _spoken_compound(raw_name, ctx.strategy)
        if not name and raw_name and not is_driver_c_token(raw_name):
            name = str(raw_name).lower()
        if "inter" in str(name).lower():
            target = "inters"
        elif "wet" in str(name).lower():
            target = "wets"
    if compound == "intermediates":
        target = "inters"
    elif compound == "wets":
        target = "wets"
    target = target or "wet tyres"
    call = str(ctx.strategy.get("call") or ctx.action or "").upper()
    rain = ""
    if isinstance(wet, dict):
        try:
            rain = f" Rain is {int(wet['rain_percentage'])} percent in {int(wet['minutes_ahead'])} minutes."
        except (KeyError, TypeError, ValueError):
            rain = ""
    if call == "BOX":
        return f"Box this lap for {target}.{rain}".strip()
    if isinstance(decision, dict):
        return f"Best fit is {target} when the evidence holds.{rain}".strip()
    return None


def _wet_tyre_choice(ctx: RaceContext, understood: Optional[Understanding]) -> Answer:
    if ctx.finished:
        return _finished("WET_TYRE_CHOICE")
    compound = understood.compound if understood and understood.compound else None
    spoken = _wet_tyre_phrase(ctx, compound=compound)
    if spoken:
        return Answer(spoken, "WET_TYRE_CHOICE", ["phase5", "wet_crossover"], "operational")
    return Answer(
        "Not enough wet evidence for a tyre call yet. Watch the forecast and the field.",
        "WET_TYRE_CHOICE",
        ["missing"],
        "unavailable",
    )


def _weather_strategy(ctx: RaceContext) -> Answer:
    if ctx.finished:
        return _finished("WEATHER_STRATEGY")
    spoken = _wet_tyre_phrase(ctx)
    if spoken:
        return Answer(spoken, "WEATHER_STRATEGY", ["phase5", "wet_crossover"], "operational")
    crossover = ctx.strategy.get("wet_crossover") if isinstance(ctx.strategy, dict) else None
    decision = crossover.get("decision") if isinstance(crossover, dict) else None
    if isinstance(decision, dict):
        target = _spoken_compound(decision.get("target_compound_name"), ctx.strategy) or "wet tyres"
        call = str(ctx.strategy.get("call") or ctx.action or "").upper()
        if call == "BOX":
            return Answer(
                f"Box this lap for {str(target).lower()}.",
                "WEATHER_STRATEGY",
                ["phase5", "wet_crossover"],
                "operational",
            )
        return Answer(
            f"Watching {target.lower()} if rain builds.",
            "WEATHER_STRATEGY",
            ["phase5", "wet_crossover"],
            "informational",
        )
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


def _proposal(ctx: RaceContext, understood: Optional[Understanding], question: str = "") -> Answer:
    if understood is None:
        understood = Understanding("PIT_PROPOSAL")
    lap = understood.lap
    if understood.pit_now:
        basis = (ctx.strategy or {}).get("cost_basis") if isinstance((ctx.strategy or {}).get("cost_basis"), dict) else {}
        completed = basis.get("lap", ctx.completed_lap)
        lap = int(completed) + 1 if completed is not None else ctx.live_lap
    if understood.extend_laps and ctx.live_lap is not None:
        lap = ctx.live_lap + int(understood.extend_laps)
    if understood.two_stop:
        from telemetry.voice_talkback.counterfactual import speak_two_stop
        from telemetry.voice_talkback.proposal_pending import asks_confirmation, set_pending_from_counterfactual

        text, facts = speak_two_stop(
            ctx,
            first_lap=understood.lap,
            compound=understood.compound,
            explain=understood.explain,
            recommend=understood.recommend,
        )
        if asks_confirmation(text):
            set_pending_from_counterfactual(
                getattr(ctx, "session_uid", None),
                counterfactual=facts,
                two_stop=True,
                compound=understood.compound,
                question=question,
            )
        return Answer(
            text,
            "PIT_PROPOSAL",
            ["strategy_sim", "counterfactual", "evaluate_stop_counterfactual"],
            "informational",
            details={"counterfactual": facts},
        )
    if lap is None:
        return Answer(
            "Tell me the lap number to compare. The current plan stays as it is.",
            "PIT_PROPOSAL",
            ["missing"],
            "unavailable",
        )
    text, facts = speak_proposal(
        ctx,
        int(lap),
        compound=understood.compound,
        explain=understood.explain,
        recommend=understood.recommend,
    )
    return Answer(text, "PIT_PROPOSAL", ["strategy_sim", "counterfactual"], "informational", details={"counterfactual": facts})


def _radio_check(question: str = "") -> Answer:
    from telemetry.engineer_v2.request_slots import answer_language

    if answer_language(question) == "it":
        return Answer("Chiaro e forte.", "RADIO_CHECK", ["talkback"], "informational")
    return Answer("Loud and clear.", "RADIO_CHECK", ["talkback"], "informational")


def speak_lap_time(ms: int) -> str:
    """Spoken lap time. 81738 ms is 'one twenty-one point seven three eight'."""
    if ms < 60000:
        return f"{ms / 1000.0:.3f} seconds"
    minutes = ms // 60000
    rest = ms % 60000
    seconds = rest // 1000
    millis = rest % 1000
    minute_word = _ONES[minutes] if minutes < len(_ONES) else str(minutes)
    if seconds < 10:
        second_words = f"oh {_ONES[seconds]}"
    elif seconds < 20:
        teens = (
            "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
            "sixteen", "seventeen", "eighteen", "nineteen",
        )
        second_words = teens[seconds - 10]
    else:
        tens = ("", "", "twenty", "thirty", "forty", "fifty")
        ten, unit = divmod(seconds, 10)
        second_words = tens[ten] if unit == 0 else f"{tens[ten]}-{_ONES[unit]}"
    point = " ".join(
        {
            "0": "zero", "1": "one", "2": "two", "3": "three", "4": "four",
            "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "nine",
        }[digit]
        for digit in f"{millis:03d}"
    )
    return f"{minute_word} {second_words} point {point}"


def _cars(ctx: RaceContext) -> list[dict]:
    return [car for car in (ctx.field_cars or []) if isinstance(car, dict)]


def _match_name(cars: list[dict], question: str) -> tuple[Optional[dict], str]:
    text = re.sub(r"[^a-z0-9 ]+", " ", question.lower())
    found = []
    for car in cars:
        if car.get("player"):
            continue
        name = str(car.get("name") or "").lower()
        parts = [part for part in name.split() if len(part) > 2]
        if parts and any(part in text for part in parts):
            found.append(car)
    if len(found) == 1:
        return found[0], "unique"
    if len(found) > 1:
        return None, "ambiguous"
    return None, "missing"


def _rival(ctx: RaceContext, ahead: bool) -> Optional[dict]:
    if ctx.position is None:
        return None
    target = ctx.position - 1 if ahead else ctx.position + 1
    found = [car for car in _cars(ctx) if car.get("position") == target and not car.get("player")]
    return found[0] if len(found) == 1 else None


def _opponent_lap(ctx: RaceContext, question: str) -> Answer:
    from telemetry.engineer_v2.grounding_enrich import display_lap_time
    from telemetry.engineer_v2.tools_race import build_race_field, resolve_driver

    brief = {
        "strategy": ctx.strategy if isinstance(ctx.strategy, dict) else {},
        "total_laps": ctx.total_laps,
    }
    field = build_race_field(ctx.telemetry_snapshot or {}, brief)
    if not field.cars and ctx.field_cars:
        from telemetry.engineer_v2.tools_race import RaceField

        player = next((c for c in ctx.field_cars if c.get("player")), None)
        field = RaceField(
            snapshot={},
            player_index=player.get("vehicle_idx") if isinstance(player, dict) else None,
            player_row={},
            participants={},
            cars=[dict(c) for c in ctx.field_cars if isinstance(c, dict)],
            progress_fresh=True,
            freshness_s=None,
            live_lap=ctx.live_lap,
            leader_ms=None,
        )
    car, kind, _trace = resolve_driver(question, field)
    if kind == "ambiguous" or kind == "team_ambiguous":
        return Answer("More than one driver matches that name.", "OPPONENT_LAP", ["live_udp"], "unavailable")
    if car is None:
        return Answer("That driver is not in this session.", "OPPONENT_LAP", ["live_udp"], "unavailable")
    lap_ms = car.get("last_lap_time_ms")
    name = car.get("name") or "That driver"
    if not isinstance(lap_ms, int):
        return Answer(f"I don't have a completed lap time for {name}.", "OPPONENT_LAP", ["live_udp"], "unavailable")
    return Answer(
        f"{name}'s last lap was {display_lap_time(lap_ms)}.",
        "OPPONENT_LAP",
        ["live_udp"],
        "informational",
        details={
            "vehicle_idx": car.get("vehicle_idx"),
            "last_lap_time_ms": lap_ms,
            "name": name,
            "race_number": car.get("race_number"),
        },
    )


def _player_pace(ctx: RaceContext, question: str) -> Answer:
    lap_ms = ctx.player_last_lap_ms
    if not isinstance(lap_ms, int):
        return Answer("I don't have your last completed lap.", "PLAYER_PACE", ["missing"], "unavailable")
    from telemetry.engineer_v2.grounding_enrich import display_lap_time

    text = f"Your last lap was {display_lap_time(lap_ms)}."
    if ctx.pace_delta_ms is not None and re.search(r"\b(improving|faster|slower|previous|pace|consistent|three)\b", question.lower()):
        delta = float(ctx.pace_delta_ms)
        if abs(delta) < 50:
            text += " It is level with the lap before."
        elif delta < 0:
            text += f" That is {abs(delta) / 1000.0:.3f} seconds faster than the lap before."
        else:
            text += f" That is {delta / 1000.0:.3f} seconds slower than the lap before."
        text += " I don't have sector or corner splits for where the time changed."
    elif re.search(r"\b(sector|corner|three laps|consistent)\b", question.lower()):
        text += " I don't have the sector or lap history that question needs."
    return Answer(text, "PLAYER_PACE", ["live_udp"], "informational", details={"last_lap_time_ms": lap_ms})


def _full_update(ctx: RaceContext) -> Answer:
    from telemetry.engineer_v2.grounding_enrich import display_lap_time
    from telemetry.spoken_text import speak_phase5_action

    parts: list[str] = []
    if ctx.position and ctx.position_source == GAP_OBSERVED:
        parts.append(f"P{ctx.position}.")
    if ctx.live_lap and ctx.total_laps:
        parts.append(f"Lap {ctx.live_lap} of {ctx.total_laps}.")
    if isinstance(ctx.player_last_lap_ms, int):
        parts.append(f"Last lap {display_lap_time(ctx.player_last_lap_ms)}.")
    if ctx.action and ctx.decision_fresh:
        parts.append(speak_phase5_action(str(ctx.action)))
    elif ctx.tyre_age is not None:
        parts.append(f"Tyres are {int(ctx.tyre_age)} laps old.")
    if ctx.gap_ahead.source == GAP_OBSERVED and ctx.gap_ahead.ms:
        parts.append(f"Car ahead is {gap_words(ctx.gap_ahead.ms)}.")
    if not parts:
        return Answer("I don't have a live race picture yet.", "FULL_UPDATE", ["missing"], "unavailable")
    return Answer(
        " ".join(parts[:5]),
        "FULL_UPDATE",
        ["live_udp", "phase5"],
        "informational",
    )


def _saved_stop(ctx: RaceContext, stops: int) -> Optional[dict]:
    """A pre-race plan for this session, if one was calculated. Never invented."""
    try:
        from telemetry.prerace_strategy import load_snapshot

        current = load_snapshot().get("current")
    except Exception:
        return None
    if not isinstance(current, dict):
        return None
    session = current.get("session") if isinstance(current.get("session"), dict) else {}
    stored = str(session.get("session_uid") or "")
    if ctx.session_uid and stored not in ("", "None") and stored != str(ctx.session_uid):
        return None
    rows = []
    if isinstance(current.get("recommended"), dict):
        rows.append(current["recommended"])
    rows.extend(row for row in current.get("alternatives") or [] if isinstance(row, dict))
    return next((row for row in rows if row.get("stops") == stops), None)


def _stop_count(ctx: RaceContext, understood: Optional[Understanding]) -> Answer:
    gated = _strategy_gate(ctx, "STOP_COUNT")
    if gated is not None:
        return gated
    stops = (ctx.strategy or {}).get("stops")
    count = len(stops) if isinstance(stops, list) else None
    plan = (ctx.strategy or {}).get("plan")
    if count is None:
        return Answer("The operational plan does not list its stops.", "STOP_COUNT", ["phase5"], "unavailable")
    asked = understood.stops if understood is not None else None
    prefix = ""
    if asked is not None:
        prefix = "Yes. " if asked == count else "No. "
    noun = "stop" if count == 1 else "stops"
    words = {0: "zero", 1: "one", 2: "two", 3: "three", 4: "four"}
    detail = f" The plan is {plan}." if plan else ""
    return Answer(f"{prefix}The operational plan has {words.get(count, count)} {noun}.{detail}", "STOP_COUNT", ["phase5"], "operational")


def _why_stops(ctx: RaceContext, understood: Optional[Understanding]) -> Answer:
    gated = _strategy_gate(ctx, "WHY_STOPS")
    if gated is not None:
        return gated
    from telemetry.engineer_v2.strategy_reasoning import speak_strategy_rationale

    asked = understood.stops if understood is not None else None
    explain = bool(understood is not None and understood.explain)
    text, facts = speak_strategy_rationale(ctx, explain=explain, asked_stops=asked)
    details = {"strategy_rationale": facts, "counterfactual": facts}
    return Answer(text, "WHY_STOPS", ["evaluate_stop_counterfactual", "phase5"], "informational", details=details)


def _stop_compare(ctx: RaceContext, understood: Optional[Understanding]) -> Answer:
    gated = _strategy_gate(ctx, "STOP_COMPARE")
    if gated is not None:
        return gated
    wanted = understood.stops if understood is not None else None
    stops = (ctx.strategy or {}).get("stops")
    current = len(stops) if isinstance(stops, list) else None
    if wanted is None:
        return Answer("Tell me which stop count to compare.", "STOP_COMPARE", ["missing"], "unavailable")
    if current == wanted:
        return Answer(
            f"The operational plan is already a {wanted}-stop. I have not changed it.",
            "STOP_COMPARE",
            ["phase5"],
            "operational",
        )
    saved = _saved_stop(ctx, int(wanted))
    if isinstance(saved, dict):
        laps = ", ".join(str(lap) for lap in (saved.get("pit_laps") or [])) or "no pit laps"
        delta = saved.get("relative_ms")
        gap = f", {float(delta) / 1000.0:.1f} seconds off the best pre-race plan" if isinstance(delta, (int, float)) else ""
        return Answer(
            f"The pre-race search has a {wanted}-stop at {laps}{gap}. I have not changed the operational pit call.",
            "STOP_COMPARE",
            ["prerace", "phase5"],
            "informational",
        )
    return Answer(
        f"A {wanted}-stop is not the operational plan. I will not switch the pit call without a scored plan in the current brief.",
        "STOP_COMPARE",
        ["phase5"],
        "informational",
    )


def _tyre_rival(ctx: RaceContext, question: str) -> Answer:
    ahead = "behind" not in question.lower() or "ahead" in question.lower()
    car = _rival(ctx, ahead)
    if car is None:
        return Answer("I can't identify that car from the live order.", "TYRE_RIVAL", ["missing"], "unavailable")
    compound = car.get("compound_actual")
    visual = car.get("compound_visual")
    name = driver_compound_name(
        int(compound) if compound is not None else None,
        visual=int(visual) if visual is not None else None,
        strategy=ctx.strategy,
        style="speech",
    )
    who = car.get("name") or ("the car ahead" if ahead else "the car behind")
    if not name:
        return Answer(f"I don't have a tyre compound for {who}.", "TYRE_RIVAL", ["live_udp"], "unavailable")
    age = car.get("tyre_age_laps")
    age_text = f", age {int(age)}" if isinstance(age, int) else ""
    return Answer(f"{who} is on {name}{age_text}.", "TYRE_RIVAL", ["live_udp"], "informational")


def _fastest(ctx: RaceContext) -> Answer:
    from telemetry.voice_talkback import race_answers

    return race_answers.answer_race_fastest_lap(ctx, "FASTEST_LAP")


def _lap_time_ahead(ctx: RaceContext) -> Answer:
    from telemetry.engineer_v2.grounding_enrich import display_lap_time

    car = _rival(ctx, True)
    lap_ms = car.get("last_lap_time_ms") if car else None
    if isinstance(lap_ms, int):
        who = car.get("name") or "The car ahead"
        return Answer(
            f"{who}'s last lap was {display_lap_time(lap_ms)}.",
            "LAP_TIME_AHEAD",
            ["live_udp"],
            "informational",
            details={"last_lap_time_ms": lap_ms},
        )
    gap = _gap(ctx, ctx.gap_ahead, "LAP_TIME_AHEAD", "ahead")
    if gap.authority == "unavailable":
        return Answer(
            "I don't have the car ahead's lap time, and the gap ahead isn't available either.",
            "LAP_TIME_AHEAD",
            ["missing"],
            "unavailable",
        )
    return Answer(
        "I don't have the car ahead's lap time.",
        "LAP_TIME_AHEAD",
        ["missing"],
        "unavailable",
    )


_SESSION_GATE_SKIP = frozenset({"RADIO_CHECK", "REPEAT_LAST_MESSAGE", "UNKNOWN_INTENT"})
_PLAN_INTENTS = frozenset(
    {
        "SHOULD_BOX",
        "CURRENT_STRATEGY",
        "PIT_WINDOW",
        "STOP_COUNT",
        "STOP_COMPARE",
        "WHY_STOPS",
        "PIT_PROPOSAL",
        "UNDERCUT_OPPORTUNITY",
        "OVERCUT_OPPORTUNITY",
        "PIT_REJOIN",
    }
)


def _uid_missing(ctx: RaceContext) -> bool:
    return getattr(ctx, "session_uid", None) in (None, "", "0")


def _no_live_session(ctx: RaceContext) -> bool:
    """No UDP session and no lap. A finished race keeps its own wording."""
    if getattr(ctx, "session_live", False) or getattr(ctx, "finished", False):
        return False
    phase = getattr(ctx, "lifecycle_phase", None) or "idle"
    if phase in ("live_confirmed", "pre_race_provisional"):
        return False
    if ctx.live_lap is not None or not _uid_missing(ctx):
        return False
    return True


def _snapshot_clause() -> tuple[str, str]:
    """Read the saved pre-race file. The words never include a pit instruction."""
    try:
        from telemetry.prerace_strategy import load_snapshot

        data = load_snapshot()
    except Exception:
        data = None
    current = data.get("current") if isinstance(data, dict) else None
    recommended = current.get("recommended") if isinstance(current, dict) else None
    if isinstance(recommended, dict) and recommended:
        return (
            "A saved pre-race plan is on file and is not promoted.",
            "saved_not_promoted",
        )
    return ("No pre-race plan is on file.", "missing_snapshot")


def _provisional_answer(ctx: RaceContext, intent: str) -> Answer:
    track = getattr(ctx, "provisional_track_name", None)
    if not track and getattr(ctx, "provisional_track_id", None) is not None:
        track = f"track {int(ctx.provisional_track_id)}"
    where = f"{track} is" if track else "The circuit selection is"
    clause, snapshot_state = _snapshot_clause()
    text = (
        f"No live session yet. {where} a provisional selection, not a confirmed session. "
        f"{clause} Not a pit call."
    )
    return Answer(
        text,
        intent,
        ["session", "prerace"],
        "unavailable",
        details={
            "lifecycle": {
                "phase": "pre_race_provisional",
                "reason": "pre_race_provisional",
                "identity": "provisional",
                "operational_promoted": False,
                "label": "NOT_A_PIT_CALL",
                "snapshot": snapshot_state,
            }
        },
    )


def _no_session_answer(ctx: RaceContext, intent: str) -> Answer:
    clause = ""
    snapshot_state = None
    reason = "no_live_session"
    if intent in _PLAN_INTENTS:
        sentence, snapshot_state = _snapshot_clause()
        clause = " " + sentence
        if snapshot_state == "missing_snapshot":
            reason = "missing_snapshot"
    phase = getattr(ctx, "lifecycle_phase", None) or "idle"
    return Answer(
        f"I don't have a live session yet.{clause} Not a pit call.",
        intent,
        ["missing"],
        "unavailable",
        details={
            "lifecycle": {
                "phase": phase,
                "reason": reason,
                "identity": "none",
                "operational_promoted": False,
                "label": "NOT_A_PIT_CALL",
                "snapshot": snapshot_state,
            }
        },
    )


def _unavailable_session(ctx: RaceContext, intent: str) -> Optional[Answer]:
    """Explicit fallback when there is nothing live to quote.

    Radio check and repeat still answer. A live or finished session keeps the
    existing wording, including a stale Phase 5 call.
    """
    if intent in _SESSION_GATE_SKIP:
        return None
    phase = getattr(ctx, "lifecycle_phase", None) or "idle"
    if phase == "pre_race_provisional" or getattr(ctx, "lifecycle_provisional", False):
        return _provisional_answer(ctx, intent)
    if _no_live_session(ctx):
        return _no_session_answer(ctx, intent)
    return None


def answer(
    intent: str,
    ctx: RaceContext,
    question: str = "",
    understood: Optional[Understanding] = None,
) -> Answer:
    held = _unavailable_session(ctx, intent)
    if held is not None:
        return held
    if intent == "TYRE_STATUS":
        return _tyres(ctx, question)
    if intent == "TYRE_LIFE":
        return _tyre_life(ctx)
    if intent == "FUEL_STATUS":
        return _fuel(ctx)
    if intent == "GAP_LEADER":
        from telemetry.voice_talkback import race_answers

        return race_answers.answer_gap_leader(ctx, intent)
    if intent == "GAP_TARGET":
        from telemetry.voice_talkback import race_answers

        return race_answers.answer_gap_target(ctx, question, intent)
    if intent == "DRIVER_LOOKUP":
        from telemetry.voice_talkback import race_answers

        folded_q = question.lower()
        rival_wing = re.search(r"\b(wing|front wing)\b", folded_q) and re.search(
            r"\b(has|did)\b", folded_q
        ) and re.search(
            r"\b(verstappen|hamilton|leclerc|sainz|norris|stroll|russell|alonso|piastri|gasly|albon|bearman|hulkenberg|ocon|bottas)\b",
            folded_q,
        )
        player_wing = re.search(r"\b(wing|front wing)\b", folded_q) and not rival_wing
        if player_wing:
            return race_answers.answer_wing_repair_question(ctx, question, intent)
        if re.search(r"\bhow long\b", question, re.I) and re.search(r"\b(stop|pit)\b", question, re.I):
            return race_answers.answer_pit_damage_question(ctx, question, intent)
        return race_answers.answer_driver_lookup(ctx, question, intent)
    if intent == "DAMAGE_STATUS" and re.search(r"\b(wing|front wing)\b", question, re.I):
        from telemetry.voice_talkback import race_answers

        folded_dmg = question.lower()
        if re.search(r"\b(change|changing|repair|should i|shall we|also|box.*wing)\b", folded_dmg):
            return race_answers.answer_wing_repair_question(ctx, question, intent)
    if intent == "GAP_TREND":
        from telemetry.voice_talkback import race_answers

        return race_answers.answer_gap_trend(ctx, question, intent)
    if intent in ("DRIVER_PIT_INTENT", "DRIVER_PLAN_REVERT"):
        from telemetry.voice_talkback.driver_plan import answer_driver_plan_change
        from telemetry.voice_talkback.understand import understand as understand_rules

        u = understood or understand_rules(question)
        return answer_driver_plan_change(ctx, question, u)
    if intent == "TYRE_CHOICE_NOW":
        from telemetry.voice_talkback.driver_intent import answer_driver_intent
        from telemetry.voice_talkback.understand import understand as understand_rules

        u = understood or understand_rules(question)
        return answer_driver_intent(ctx, question, u)
    if intent == "NEXT_PLANNED_STOP":
        return _next_planned_stop(ctx)
    if intent == "TALK_CONTROL":
        return _talk_control(ctx, question)
    if intent == "PIT_PLAN_REJECT":
        return _pit_plan_reject(ctx)
    if intent == "PIT_PLAN_CONFIRM":
        return _pit_plan_confirm(ctx)
    if intent == "PLAYER_LAP_HISTORY":
        from telemetry.voice_talkback.player_lap_speech import answer_player_lap_history

        from telemetry.voice_talkback.understand import understand as understand_rules

        u = understood or understand_rules(question)
        return answer_player_lap_history(ctx, question, u)
    if intent == "RIVAL_LAP_DELTA":
        from telemetry.voice_talkback.player_lap_speech import answer_rival_lap_delta

        from telemetry.voice_talkback.understand import understand as understand_rules

        u = understood or understand_rules(question)
        return answer_rival_lap_delta(ctx, question, u)
    if intent == "TRANSCRIPT_GATE":
        return Answer("", intent, ["gate"], "informational")
    if intent == "DAMAGE_ACK":
        from telemetry.engineer_v2.request_slots import answer_language
        from telemetry.phase5_damage import maybe_set_damage_ack_from_driver_text

        maybe_set_damage_ack_from_driver_text(question, ctx.telemetry_snapshot or {})
        if answer_language(question) == "it":
            text = "Ricevuto. Continuiamo a monitorare."
        else:
            text = "Copy. We'll keep monitoring."
        return Answer(text, "DAMAGE_ACK", ["live_udp", "set_damage_ack"], "informational")
    if intent == "DRIVER_FEEDBACK":
        from telemetry.engineer_v2.request_slots import answer_language
        from telemetry.voice_talkback.driver_feedback import log_driver_feedback

        log_driver_feedback(ctx.session_uid, question, topic="handling")
        if answer_language(question) == "it":
            text = "Ricevuto. Registrato."
        else:
            text = "Copy. Logged."
        return Answer(text, "DRIVER_FEEDBACK", ["driver_feedback"], "informational")
    if intent == "TARGET_LAP_TIME":
        from telemetry.voice_talkback import race_answers

        return race_answers.answer_target_lap(ctx, question, intent)
    if intent == "OVERTAKE_STRATEGY":
        from telemetry.voice_talkback import race_answers

        return race_answers.answer_overtake_wait(ctx, intent)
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
        return _undercut(ctx, False, question)
    if intent == "OVERCUT_OPPORTUNITY":
        return _undercut(ctx, True, question)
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
    if intent == "WET_TYRE_CHOICE":
        return _wet_tyre_choice(ctx, understood)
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
    if intent == "PIT_PROPOSAL":
        return _proposal(ctx, understood, question)
    if intent == "RADIO_CHECK":
        return _radio_check(question)
    if intent == "LAP_TIME_AHEAD":
        return _lap_time_ahead(ctx)
    if intent == "OPPONENT_LAP":
        return _opponent_lap(ctx, question)
    if intent == "PLAYER_PACE":
        return _player_pace(ctx, question)
    if intent == "FULL_UPDATE":
        return _full_update(ctx)
    if intent == "STOP_COUNT":
        return _stop_count(ctx, understood)
    if intent == "WHY_STOPS":
        return _why_stops(ctx, understood)
    if intent == "STOP_COMPARE":
        return _stop_compare(ctx, understood)
    if intent == "TYRE_RIVAL":
        return _tyre_rival(ctx, question)
    if intent == "FASTEST_LAP":
        return _fastest(ctx)
    if question.strip():
        return Answer(
            "I didn't catch a race question in that. Ask about the gap, the stop, or a lap to compare.",
            "UNKNOWN_INTENT",
            ["none"],
            "unavailable",
        )
    return Answer("Stand by. Say that again.", "UNKNOWN_INTENT", ["none"], "unavailable")


def answer_text(question: str, ctx: RaceContext, previous: Optional[Understanding] = None, llm=None) -> Answer:
    from telemetry.voice_talkback.proposal_pending import note_driver_turn, resolve_proposal_followup

    session_uid = getattr(ctx, "session_uid", None)
    followup = resolve_proposal_followup(
        question,
        session_uid,
        previous_intent=previous.intent if previous is not None else None,
    )
    if followup is not None:
        understood = Understanding(followup)
    else:
        understood = understand(question, previous, llm)
    spoken = answer(understood.intent, ctx, question, understood)
    note_driver_turn(
        session_uid,
        understood.intent,
        settled=understood.intent in ("PIT_PLAN_CONFIRM", "PIT_PLAN_REJECT"),
    )
    spoken.details = {
        **spoken.details,
        "understanding": {
            "intent": understood.intent,
            "lap": understood.lap,
            "compound": understood.compound,
            "follow_up": understood.follow_up,
            "source": understood.source,
            "compound": understood.compound,
            "pit_now": understood.pit_now,
            "extend_laps": understood.extend_laps,
            "two_stop": understood.two_stop,
        },
    }
    return spoken
