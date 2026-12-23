"""Grounded spoken answers for Block 3 race-field questions (v1 / rules path)."""
from __future__ import annotations

import re
from typing import Any

from telemetry.engineer_v2 import tools_race
from telemetry.engineer_v2.race_prefetch import infer_gap_trend_target
from telemetry.engineer_v2.tools_race import (
    build_race_field,
    compute_target_lap_time,
    evaluate_overtake_strategy,
    evaluate_rejoin_projection,
    gap_to_target_ms,
    resolve_driver,
)
from telemetry.engineer_v2.tools_registry import ToolSession
from telemetry.engineer_v2.grounding_enrich import display_lap_time
from telemetry.voice_talkback.query import Answer, gap_words


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _telemetry(ctx: Any) -> dict[str, Any]:
    snap = getattr(ctx, "telemetry_snapshot", None)
    return dict(snap) if isinstance(snap, dict) else {}


def _brief(ctx: Any) -> dict[str, Any]:
    snap = getattr(ctx, "brief_snapshot", None)
    if isinstance(snap, dict) and snap:
        return dict(snap)
    return {"strategy": ctx.strategy if isinstance(ctx.strategy, dict) else {}, "total_laps": ctx.total_laps}


def _extract_name_hint(question: str) -> str | None:
    m = re.search(r"\b(?:with|con)\s+([a-z][a-z\s'-]{2,})", question, re.I)
    if m:
        return m.group(1).strip()
    return None


def answer_gap_leader(ctx: Any, intent: str = "GAP_LEADER") -> Answer:
    if ctx.finished:
        return Answer("The session is not live.", intent, ["session"], "unavailable")
    if ctx.position == 1:
        return Answer("You are leading. No gap to the leader.", intent, ["live_udp"], "informational")
    session = ToolSession(snapshot=_telemetry(ctx), brief=_brief(ctx))
    report = tools_race.tool_get_gap(session, {"to": "leader"})
    if not report.available:
        return Answer("Stand by. No reliable gap available.", intent, ["missing"], "unavailable")
    ms = report.result.get("gap_ms")
    if ms is None:
        return Answer("Stand by. No reliable gap available.", intent, ["missing"], "unavailable")
    return Answer(
        f"Gap to the leader, {gap_words(int(ms))}.",
        intent,
        ["live_udp", "get_gap"],
        "informational",
        details=report.result,
    )


def answer_gap_target(ctx: Any, question: str, intent: str = "GAP_TARGET") -> Answer:
    if ctx.finished:
        return Answer("The session is not live.", intent, ["session"], "unavailable")
    field = build_race_field(_telemetry(ctx), _brief(ctx))
    player = next((c for c in field.cars if c.get("player")), None)
    car, kind, trace = resolve_driver(question, field)
    if kind == "team_ambiguous":
        names = ", ".join(trace.get("drivers") or [])
        return Answer(f"Two drivers match that team: {names}. Which one?", intent, ["live_udp"], "unavailable")
    if kind == "ambiguous":
        return Answer("More than one driver matches that.", intent, ["live_udp"], "unavailable")
    if car is None:
        hint = _extract_name_hint(question)
        if hint:
            return Answer(f"I can't find {hint.title()} in the session.", intent, ["missing"], "unavailable")
        return Answer("Stand by. No reliable gap available.", intent, ["missing"], "unavailable")
    if player is None:
        return Answer("Stand by. No reliable gap available.", intent, ["missing"], "unavailable")
    if car.get("player"):
        return Answer("That is us.", intent, ["live_udp"], "informational")
    ms = gap_to_target_ms(player, car)
    if ms is None:
        return Answer("Stand by. No reliable gap available.", intent, ["missing"], "unavailable")
    if re.search(r"\bgap to\s+p\s*(\d{1,2})\b", question, re.I):
        name = f"P{car.get('position')}"
    else:
        name = car.get("name") or f"P{car.get('position')}"
    p_pos = int(player.get("position") or 0)
    c_pos = int(car.get("position") or 0)
    gap_phrase = gap_words(int(ms))
    if c_pos < p_pos:
        text = f"{name} is {gap_phrase} ahead."
    else:
        text = f"{name} is {gap_phrase} behind."
    return Answer(
        text,
        intent,
        ["live_udp", "get_gap"],
        "informational",
        details={"gap_ms": ms, "trace": trace, "vehicle_idx": car.get("vehicle_idx")},
    )


def answer_driver_lookup(ctx: Any, question: str, intent: str = "DRIVER_LOOKUP") -> Answer:
    if ctx.finished:
        return Answer("The session is not live.", intent, ["session"], "unavailable")
    folded = question.lower()
    if re.search(r"\b(wing|ala)\b", folded) and not (
        re.search(r"\b(has|did)\b", folded)
        and re.search(
            r"\b(verstappen|hamilton|leclerc|sainz|norris|stroll|russell|alonso|piastri)\b",
            folded,
        )
    ):
        if re.search(r"\b(my|our|should i|shall we|also)\b", folded) or not re.search(r"\b(has|did)\b", folded):
            return answer_wing_repair_question(ctx, question, intent)
    if re.search(r"\b(pitted|pit stop|box)\b", folded) and re.search(r"\b(how long|has|did)\b", folded):
        return answer_pit_damage_question(ctx, question, intent)
    field = build_race_field(_telemetry(ctx), _brief(ctx))
    car, kind, trace = resolve_driver(question, field)
    if kind == "team_ambiguous":
        names = ", ".join(trace.get("drivers") or [])
        return Answer(f"Two drivers match that team: {names}. Which one?", intent, ["live_udp"], "unavailable")
    if kind == "ambiguous":
        return Answer("More than one driver matches that name.", intent, ["live_udp"], "unavailable")
    if car is None:
        hint = _extract_name_hint(question) or "that driver"
        if "where is" in folded or "dove" in folded:
            for token in re.findall(r"\b(verstappen|leclerc|stroll|norris)\b", folded):
                hint = token
        return Answer(f"I can't find {hint.title()} in the session.", intent, ["live_udp"], "unavailable")
    if car.get("player"):
        pos = car.get("position")
        return Answer(f"You are P{pos}." if pos else "That is us.", intent, ["live_udp"], "informational")
    name = car.get("name") or "That car"
    pos = car.get("position")
    compound = car.get("compound_actual")
    visual = car.get("compound_visual")
    age = car.get("tyre_age_laps")
    bits = [f"{name} is P{pos}."]
    from telemetry.driver_tyre_speech import driver_compound_name

    label = driver_compound_name(
        compound,
        visual=_int(visual) if visual is not None else None,
        style="speech",
    )
    if label:
        bits.append(f"on {label}")
    if isinstance(age, int):
        bits.append(f"tyre age {age} laps.")
    text = " ".join(bits)
    return Answer(text, intent, ["live_udp"], "informational", details={"trace": trace, "driver": car})


def answer_gap_trend(ctx: Any, question: str, intent: str = "GAP_TREND") -> Answer:
    if ctx.finished:
        return Answer("The session is not live.", intent, ["session"], "unavailable")
    target = infer_gap_trend_target(question)
    if not target:
        return Answer("No gap trend yet.", intent, ["phase5"], "unavailable")
    session = ToolSession(snapshot=_telemetry(ctx), brief=_brief(ctx))
    report = tools_race.tool_get_gap_trend(session, {"target": target, "laps": 3})
    if not report.available:
        return Answer("No gap trend yet.", intent, ["phase5"], "unavailable")
    delta = report.result.get("delta_ms")
    gaining = report.result.get("gaining_on_target")
    if delta is None:
        return Answer("No gap trend yet.", intent, ["phase5"], "unavailable")
    seconds = abs(float(delta)) / 1000.0
    if target == "behind":
        if gaining:
            text = f"Gaining on the car behind, about {seconds:.1f} seconds over the last few laps."
        else:
            text = f"Losing time to the car behind, about {seconds:.1f} seconds over the last few laps."
    else:
        if gaining:
            text = f"Closing on the car ahead, about {seconds:.1f} seconds over the last few laps."
        else:
            text = f"Not closing on the car ahead. Gap opened about {seconds:.1f} seconds."
    return Answer(text, intent, ["live_udp", "phase5", "get_gap_trend"], "informational", details=report.result)


def answer_target_lap(ctx: Any, question: str, intent: str = "TARGET_LAP_TIME") -> Answer:
    if ctx.finished:
        return Answer("The session is not live.", intent, ["session"], "unavailable")
    field = build_race_field(_telemetry(ctx), _brief(ctx))
    car, _, _ = resolve_driver(question, field)
    folded = question.lower()
    if car is None and re.search(r"\b(ahead|davanti|in front)\b", folded):
        car, _, _ = resolve_driver(question, field, to="ahead")
    elif car is None and re.search(r"\b(behind|dietro)\b", folded):
        car, _, _ = resolve_driver(question, field, to="behind")
    elif car is None and re.search(r"\b(target lap|tempo obiettivo)\b", folded):
        car, _, _ = resolve_driver(question, field, to="ahead")
    elif car is None and re.search(r"\b(behind|dietro|car behind)\b", folded):
        car, _, _ = resolve_driver(question, field, to="behind")
    payload = compute_target_lap_time(_telemetry(ctx), _brief(ctx), target=car)
    if payload.get("status") != "ok":
        return Answer("I can't compute a target lap time right now.", intent, ["missing"], "unavailable")
    ms = int(payload["required_lap_time_ms"])
    unc = int(payload.get("uncertainty_ms") or 0)
    who = payload.get("target_name") or "that car"
    feas = payload.get("feasible_with_current_pace")
    feas_bit = " Feasible at your current pace." if feas else " That is quicker than your recent pace."
    mode = payload.get("mode")
    if mode == "hold":
        core = (
            f"Target lap to keep {who} behind at the flag is about {display_lap_time(ms)}"
            f" — the slowest lap that still holds them back"
        )
    else:
        core = f"Target lap to catch {who} is about {display_lap_time(ms)}"
    return Answer(
        f"{core}, plus or minus {unc / 1000:.1f} seconds.{feas_bit}",
        intent,
        ["live_udp", "get_target_lap_time"],
        "informational",
        details=payload,
    )


def answer_rejoin_traffic(ctx: Any, intent: str = "PIT_REJOIN") -> Answer:
    if ctx.finished:
        return Answer("The session is not live.", intent, ["session"], "unavailable")
    payload = evaluate_rejoin_projection(_telemetry(ctx), _brief(ctx))
    if payload.get("status") != "ok":
        shadow = ctx.shadow_rejoin or {}
        if shadow.get("predicted_rejoin_position") is not None:
            return Answer(
                f"Estimated pit exit is P{int(shadow['predicted_rejoin_position'])}. Shadow estimate only, not verified.",
                intent,
                ["phase8_3"],
                "experimental",
                experimental=True,
            )
        return Answer("Not enough data for a rejoin estimate.", intent, ["track_position"], "unavailable")
    pos = int(payload["rejoin_expected"])
    worst = int(payload.get("rejoin_worst") or pos)
    estimate = bool(payload.get("pit_loss_is_estimate"))
    text = "Estimated rejoin"
    if estimate:
        text = "Estimated rejoin"
    text += f" P{pos}"
    if worst != pos:
        text += f", worst P{worst}"
    text += " from live gaps and pit loss"
    if estimate:
        text += ", not verified"
    text += "."
    return Answer(text, intent, ["track_position", "evaluate_rejoin"], "informational", details=payload)


def answer_overtake_wait(ctx: Any, intent: str = "OVERTAKE_STRATEGY") -> Answer:
    payload = evaluate_overtake_strategy(_telemetry(ctx), _brief(ctx))
    if payload.get("status") != "ok":
        return Answer("Not enough data on the cars ahead.", intent, ["missing"], "unavailable")
    rec = str(payload.get("recommendation"))
    reasons = [str(r) for r in (payload.get("reasons") or []) if r]
    pace_reason = next((r for r in reasons if "pace" in r.lower()), None)
    tyre_reason = next((r for r in reasons if "tyre age" in r.lower() or "18+" in r), None)
    if rec == "wait_for_their_stops":
        if pace_reason and not tyre_reason:
            text = "Wait. The cars directly ahead are slower on recent pace."
        elif tyre_reason:
            text = "Wait for the cars ahead to pit. Their tyres are old enough that stops are likely soon."
        elif reasons:
            text = f"Wait. {reasons[0]}."
        else:
            text = "Wait for the cars ahead to pit."
    elif rec == "consider_passing":
        if reasons and "pace" in reasons[0].lower():
            text = "You can attack now. The cars directly ahead are not slower on recent pace."
        elif reasons:
            text = f"You can attack now. {reasons[0].capitalize()}."
        else:
            text = "You can attack now."
    else:
        text = "No cars ahead to pass."
    return Answer(text, intent, ["live_udp", "phase5"], "informational", details=payload)


def answer_wing_repair_question(ctx: Any, question: str, intent: str = "DAMAGE_STATUS") -> Answer:
    """Player wing repair vs Phase 5 plan — never a DRIVER_LOOKUP dead end."""
    if ctx.finished:
        return Answer("The session is not live.", intent, ["session"], "unavailable")
    damage = ctx.damage if isinstance(ctx.damage, dict) else {}
    try:
        fw = int(damage.get("front_wing_damage") or 0)
    except (TypeError, ValueError):
        fw = 0
    strategy = ctx.strategy if isinstance(ctx.strategy, dict) else {}
    repair = bool(strategy.get("repair_front_wing"))
    call = str(strategy.get("call") or ctx.action or "").upper()
    target = strategy.get("target_lap")
    live = ctx.live_lap
    stop_soon = call == "BOX" or (
        target is not None
        and live is not None
        and int(target) <= int(live) + 1
    )
    if fw <= 0 and not repair:
        return Answer("No front wing damage reported.", intent, ["live_udp", "phase5"], "informational")
    if repair and stop_soon:
        return Answer(
            "Yes, change the front wing at this stop — that is in the Phase 5 plan.",
            intent,
            ["live_udp", "phase5"],
            "informational",
            details={"repair_front_wing": True, "front_wing_damage": fw},
        )
    if repair:
        lap_bit = f" on lap {int(target)}" if target is not None else ""
        return Answer(
            f"Front wing repair is planned{lap_bit}; keep running until that stop.",
            intent,
            ["live_udp", "phase5"],
            "informational",
        )
    if fw > 0:
        return Answer(
            f"Front wing is at {fw} percent — no wing change in the current plan.",
            intent,
            ["live_udp", "phase5"],
            "informational",
        )
    return Answer("No wing change planned.", intent, ["phase5"], "informational")


def answer_pit_damage_question(ctx: Any, question: str, intent: str = "DRIVER_LOOKUP") -> Answer:
    field = build_race_field(_telemetry(ctx), _brief(ctx))
    car, kind, _ = resolve_driver(question, field)
    if car is None:
        hint = _extract_name_hint(question) or "that driver"
        return Answer(f"I can't find {hint.title()} in the session.", intent, ["missing"], "unavailable")
    name = car.get("name") or "That driver"
    stops = car.get("num_pit_stops")
    folded = question.lower()
    if "wing" in folded or "ala" in folded:
        return Answer(f"Wing changes for {name} are not visible in this telemetry.", intent, ["live_udp"], "unavailable")
    if re.search(r"\bhas\b", folded) and "pit" in folded:
        if stops is not None:
            return Answer(f"{name} has made {int(stops)} pit stop(s).", intent, ["live_udp"], "informational")
        return Answer(f"No pit stop count for {name}.", intent, ["missing"], "unavailable")
    if re.search(r"\bhow long\b", folded) and re.search(r"\b(stop|pit)\b", folded):
        pit_ms = car.get("pit_lane_time_ms") or car.get("pit_stop_timer_ms")
        if pit_ms is not None:
            seconds = float(pit_ms) / 1000.0
            return Answer(
                f"{name}'s pit stop was about {seconds:.1f} seconds.",
                intent,
                ["live_udp"],
                "informational",
            )
        return Answer(f"Pit lane time for {name} is not visible in this telemetry.", intent, ["live_udp"], "unavailable")
    if stops is not None:
        return Answer(f"{name} has made {int(stops)} pit stop(s).", intent, ["live_udp"], "informational")
    return Answer(f"No pit data for {name}.", intent, ["missing"], "unavailable")


def _surname(question: str) -> str:
    folded = question.lower()
    for token in (
        "verstappen",
        "hamilton",
        "leclerc",
        "sainz",
        "norris",
        "stroll",
        "russell",
        "piastri",
        "alonso",
    ):
        if token in folded:
            return token.title()
    return "that rival"


def answer_undercut_named(ctx: Any, question: str, *, over: bool = False) -> Answer:
    intent = "OVERCUT_OPPORTUNITY" if over else "UNDERCUT_OPPORTUNITY"
    field = build_race_field(_telemetry(ctx), _brief(ctx))
    car, kind, _ = resolve_driver(question, field)
    surname = _surname(question)
    if car is None or kind in ("missing", "ambiguous", "team_ambiguous"):
        return Answer(
            f"Not enough data on {surname} yet.",
            intent,
            ["live_udp", "get_driver"],
            "unavailable",
        )
    name = str(car.get("name") or surname)
    player = next((row for row in field.cars if row.get("player")), None)
    opp_ms = car.get("last_lap_time_ms")
    player_ms = player.get("last_lap_time_ms") if player else None
    if not isinstance(opp_ms, int) or not isinstance(player_ms, int):
        return Answer(
            f"Not enough data on {name} yet.",
            intent,
            ["live_udp", "get_driver"],
            "unavailable",
        )
    delta_s = round((player_ms - opp_ms) / 1000.0, 1)
    brief = _brief(ctx)
    pit_s, _, _ = tools_race.pit_loss_s(brief)
    mode = "Overcut" if over else "Undercut"
    if abs(delta_s) < 0.05:
        pace_bit = f"Your pace matches {name} on the last lap."
    elif delta_s < 0:
        pace_bit = f"You are about {abs(delta_s):.1f} seconds a lap faster than {name}."
    else:
        pace_bit = f"You are about {delta_s:.1f} seconds a lap slower than {name}."
    text = (
        f"{pace_bit} Pit loss is about {pit_s:.1f} seconds. "
        f"An {mode.lower()} on {name} needs green-flag laps; not a pit call."
    )
    return Answer(text, intent, ["live_udp", "get_driver", "phase5"], "informational", details={"delta_s": delta_s})


def answer_race_fastest_lap(ctx: Any, intent: str = "FASTEST_LAP") -> Answer:
    rows = tools_race.race_session_best_laps(_telemetry(ctx), _brief(ctx))
    if not rows:
        return Answer("I don't have session-best laps yet.", intent, ["missing"], "unavailable")
    best = min(rows, key=lambda row: int(row["best_lap_time_ms"]))
    who = "You" if best.get("player") else (best.get("name") or "A car")
    return Answer(
        f"Fastest lap so far is {who}, {display_lap_time(int(best['best_lap_time_ms']))}.",
        intent,
        ["live_udp", "get_standings"],
        "informational",
        details={"best_lap_time_ms": best["best_lap_time_ms"], "driver": who},
    )