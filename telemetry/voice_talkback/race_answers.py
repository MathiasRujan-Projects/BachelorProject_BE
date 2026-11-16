"""Grounded spoken answers for Block 3 race-field questions (v1 / rules path)."""
from __future__ import annotations

from typing import Any, Optional

from telemetry.engineer_v2.tools_race import (
    _interval_ms,
    build_race_field,
    compute_target_lap_time,
    evaluate_overtake_strategy,
    evaluate_rejoin_projection,
    resolve_driver,
)
from telemetry.engineer_v2.tools_registry import ToolSession
from telemetry.engineer_v2 import tools_race
from telemetry.voice_talkback.query import Answer, gap_words, speak_lap_time


def _telemetry(ctx: Any) -> dict[str, Any]:
    snap = getattr(ctx, "telemetry_snapshot", None)
    return dict(snap) if isinstance(snap, dict) else {}


def _brief(ctx: Any) -> dict[str, Any]:
    snap = getattr(ctx, "brief_snapshot", None)
    if isinstance(snap, dict) and snap:
        return dict(snap)
    return {"strategy": ctx.strategy if isinstance(ctx.strategy, dict) else {}, "total_laps": ctx.total_laps}


def _fresh_unavailable(intent: str) -> Answer:
    return Answer("Stand by. No reliable gap available.", intent, ["missing"], "unavailable")


def answer_gap_leader(ctx: Any, intent: str = "GAP_LEADER") -> Answer:
    if ctx.finished:
        return Answer("The session is not live.", intent, ["session"], "unavailable")
    if ctx.position == 1:
        return Answer("You are leading. No gap to the leader.", intent, ["live_udp"], "informational")
    session = ToolSession(snapshot=_telemetry(ctx), brief=_brief(ctx))
    report = tools_race.tool_get_gap(session, {"to": "leader"})
    if not report.available:
        return _fresh_unavailable(intent)
    ms = report.result.get("gap_ms")
    if ms is None:
        return _fresh_unavailable(intent)
    return Answer(f"Gap to the leader, {gap_words(int(ms))}.", intent, ["live_udp"], "informational", details=report.result)


def answer_gap_target(ctx: Any, question: str, intent: str = "GAP_TARGET") -> Answer:
    if ctx.finished:
        return Answer("The session is not live.", intent, ["session"], "unavailable")
    field = build_race_field(_telemetry(ctx), _brief(ctx))
    player = next((c for c in field.cars if c.get("player")), None)
    car, kind, trace = resolve_driver(question, field)
    if kind == "ambiguous":
        return Answer("More than one driver matches that.", intent, ["live_udp"], "unavailable")
    if car is None or player is None:
        return Answer("Gap ahead is not available.", intent, ["missing"], "unavailable")
    if car.get("player"):
        return Answer("That is us.", intent, ["live_udp"], "informational")
    ms = _interval_ms(player, car)
    if ms is None:
        return Answer("Gap ahead is not available.", intent, ["missing"], "unavailable")
    name = car.get("name") or f"P{car.get('position')}"
    p_pos = int(player.get("position") or 0)
    c_pos = int(car.get("position") or 0)
    side = "ahead" if c_pos < p_pos else "behind"
    return Answer(
        f"Gap {side} of {name}, {gap_words(abs(int(ms)))}.",
        intent,
        ["live_udp"],
        "informational",
        details={"gap_ms": ms, "trace": trace},
    )


def answer_driver_lookup(ctx: Any, question: str, intent: str = "DRIVER_LOOKUP") -> Answer:
    if ctx.finished:
        return Answer("The session is not live.", intent, ["session"], "unavailable")
    field = build_race_field(_telemetry(ctx), _brief(ctx))
    car, kind, trace = resolve_driver(question, field)
    if kind == "ambiguous":
        return Answer("More than one driver matches that name.", intent, ["live_udp"], "unavailable")
    if car is None:
        return Answer("That driver is not in this session.", intent, ["live_udp"], "unavailable")
    if car.get("player"):
        pos = car.get("position")
        return Answer(f"You are P{pos}." if pos else "That is us.", intent, ["live_udp"], "informational")
    name = car.get("name") or "That car"
    pos = car.get("position")
    compound = car.get("compound_actual")
    age = car.get("tyre_age_laps")
    from telemetry.engineer_v2.tools_race import compound_label

    bits = [f"{name} is P{pos}."]
    if compound is not None:
        bits.append(f"On {compound_label(compound)}")
    if isinstance(age, int):
        bits.append(f"tyre age {age} laps.")
    text = " ".join(bits)
    return Answer(text, intent, ["live_udp"], "informational", details={"trace": trace, "driver": car})


def answer_gap_trend(ctx: Any, question: str, intent: str = "GAP_TREND") -> Answer:
    if ctx.finished:
        return Answer("The session is not live.", intent, ["session"], "unavailable")
    folded = question.lower()
    target = "behind" if "behind" in folded or "dietro" in folded else "ahead"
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
            text = f"Not gaining on the car behind. Gap opened about {seconds:.1f} seconds over the last few laps."
    else:
        if gaining:
            text = f"Closing on the car ahead, about {seconds:.1f} seconds over the last few laps."
        else:
            text = f"Not closing on the car ahead. Gap opened about {seconds:.1f} seconds."
    return Answer(text, intent, ["live_udp", "phase5"], "informational", details=report.result)


def answer_target_lap(ctx: Any, question: str, intent: str = "TARGET_LAP_TIME") -> Answer:
    if ctx.finished:
        return Answer("The session is not live.", intent, ["session"], "unavailable")
    field = build_race_field(_telemetry(ctx), _brief(ctx))
    car, _, _ = resolve_driver(question, field, to="ahead")
    if car is None:
        car, _, _ = resolve_driver(question, field, to="behind")
    payload = compute_target_lap_time(_telemetry(ctx), _brief(ctx), target=car)
    if payload.get("status") != "ok":
        return Answer("I can't compute a target lap time right now.", intent, ["missing"], "unavailable")
    ms = int(payload["required_lap_time_ms"])
    unc = int(payload.get("uncertainty_ms") or 0)
    who = payload.get("target_name") or "that car"
    return Answer(
        f"Target lap to match {who} is about {speak_lap_time(ms)}, plus or minus {unc / 1000:.1f} seconds.",
        intent,
        ["live_udp"],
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
                f"Estimated pit exit is P{int(shadow['predicted_rejoin_position'])}. Shadow estimate only.",
                intent,
                ["phase8_3"],
                "experimental",
                experimental=True,
            )
        return Answer("Not enough data for a rejoin estimate.", intent, ["track_position"], "unavailable")
    pos = int(payload["rejoin_expected"])
    worst = int(payload.get("rejoin_worst") or pos)
    game = payload.get("game_pit_rejoin_position")
    text = f"Estimated rejoin P{pos}"
    if worst != pos:
        text += f", worst P{worst}"
    text += " from live gaps and pit loss."
    if game is not None and int(game) != pos:
        text += f" Game estimate was P{int(game)}; I am not using that figure."
    return Answer(text + ".", intent, ["track_position"], "informational", details=payload)


def answer_overtake_wait(ctx: Any, intent: str = "OVERTAKE_STRATEGY") -> Answer:
    payload = evaluate_overtake_strategy(_telemetry(ctx), _brief(ctx))
    if payload.get("status") != "ok":
        return Answer("Not enough data on the cars ahead.", intent, ["missing"], "unavailable")
    rec = str(payload.get("recommendation"))
    if rec == "wait_for_their_stops":
        text = "Wait for the cars ahead to pit. Their tyres are old enough that stops are likely soon."
    elif rec == "consider_passing":
        text = "You can attack now. The cars directly ahead are not on heavily aged tyres."
    else:
        text = "No cars ahead to pass."
    return Answer(text, intent, ["live_udp", "phase5"], "informational", details=payload)


def answer_pit_damage_question(ctx: Any, question: str, intent: str = "DRIVER_LOOKUP") -> Answer:
    field = build_race_field(_telemetry(ctx), _brief(ctx))
    car, kind, _ = resolve_driver(question, field)
    if car is None:
        return Answer("I can't identify that driver.", intent, ["missing"], "unavailable")
    name = car.get("name") or "That driver"
    stops = car.get("num_pit_stops")
    folded = question.lower()
    if "wing" in folded:
        return Answer(f"Wing changes for {name} are not visible in this telemetry.", intent, ["live_udp"], "unavailable")
    if "pit stop" in folded and "how long" in folded:
        return Answer(f"Pit lane time for {name} is not visible in this telemetry.", intent, ["live_udp"], "unavailable")
    if stops is not None:
        return Answer(f"{name} has made {int(stops)} pit stop(s).", intent, ["live_udp"], "informational")
    return Answer(f"No pit data for {name}.", intent, ["missing"], "unavailable")