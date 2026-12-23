#!/usr/bin/env python3
"""Mathias question catalogue — rules planner on synthetic Monza session."""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_ENGINEER_V2_RULES_FAST", "1")

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests.test_engineer_v2_tools_race import _synthetic_20_car  # noqa: E402
from tests.test_phase5_review_outcomes import PlanForPitToolTests  # noqa: E402
from telemetry.engineer_v2.race_prefetch import infer_get_gap_args, prefetch_args_for_tool  # noqa: E402
from telemetry.engineer_v2.tools_registry import ToolSession, invoke_tool  # noqa: E402
from telemetry.engineer_v2.trace import utc_now_iso  # noqa: E402
from telemetry.voice_talkback.context import build_context  # noqa: E402
from telemetry.voice_talkback.understand import understand  # noqa: E402
from telemetry.voice_talkback.query import answer_text  # noqa: E402
from telemetry.voice_talkback.conversation_gate import evaluate_transcript_gate, reset_gate_state  # noqa: E402

_RAW_CODE = re.compile(
    r"\b(pit_lap_not_in_future|no_legal_plan_at_pit_lap|UNKNOWN_INTENT|_ACK)\b",
    re.I,
)
_HONEST_UNAVAILABLE = re.compile(
    r"\b(not current|not available|no reliable|stand by|didn't catch|no damage|no figure|no lap|forecast is unavailable)\b",
    re.I,
)

SOURCE_EQUIV: dict[str, frozenset[str]] = {
    "get_gap": frozenset({"get_gap", "live_udp", "track_position"}),
    "get_gap_trend": frozenset({"get_gap_trend", "live_udp"}),
    "get_player_lap_history": frozenset({"get_player_lap_history", "live_udp"}),
    "get_target_lap_time": frozenset({"get_target_lap_time", "live_udp", "phase5"}),
    "plan_for_pit": frozenset({"plan_for_pit", "phase5_sim", "rules_fast_path"}),
    "evaluate_rejoin": frozenset({"evaluate_rejoin", "phase5"}),
    "set_damage_ack": frozenset({"set_damage_ack", "live_udp"}),
    "driver_feedback": frozenset({"driver_feedback"}),
}


def _sources_match(sources: list[str], tool: str) -> bool:
    actual = {_name(s) for s in sources}
    expected = SOURCE_EQUIV.get(tool, frozenset({tool}))
    return bool(actual & expected)


def _name(token: str) -> str:
    return str(token or "").strip().lower()


@dataclass
class Case:
    question: str
    intent: str
    tool: str | None = None
    fragment: str | None = None
    car: str | None = None
    check: Callable[[dict[str, Any]], bool] | None = None
    wet_eval: bool = False


def _gap_target_check(row: dict[str, Any], *, text_ok: Callable[[str], bool]) -> bool:
    if row.get("intent") != "GAP_TARGET":
        return False
    text = str(row.get("text") or "")
    if not text_ok(text):
        return False
    raw_sources = [s.strip() for s in str(row.get("tool_called") or "").split(",") if s.strip()]
    return _sources_match(raw_sources, "get_gap")


def _default_check(row: dict[str, Any], c: Case) -> bool:
    if row["intent"] != c.intent:
        return False
    text = str(row["text"] or "")
    if _RAW_CODE.search(text) or "None" in text:
        return False
    if c.fragment and c.fragment.lower() not in text.lower():
        return False
    if c.car and c.car.lower() not in text.lower():
        return False
    if c.tool:
        raw_sources = [s.strip() for s in str(row.get("tool_called") or "").split(",") if s.strip()]
        in_sources = _sources_match(raw_sources, c.tool)
        if not in_sources and not _HONEST_UNAVAILABLE.search(text):
            return False
    return True


CASES: list[Case] = [
    Case("radio check", "RADIO_CHECK", fragment="Loud and clear"),
    Case("can you hear me", "RADIO_CHECK", fragment="Loud and clear"),
    Case("do you copy", "RADIO_CHECK", fragment="Loud and clear"),
    Case("mi senti", "RADIO_CHECK", fragment="Loud and clear"),
    Case("previous lap time", "PLAYER_LAP_HISTORY", "get_player_lap_history", "last lap"),
    Case("compare last lap to the two before", "PLAYER_LAP_HISTORY", "get_player_lap_history", "lap before"),
    Case("what's my best lap", "PLAYER_LAP_HISTORY", fragment="best"),
    Case("target lap", "TARGET_LAP_TIME", "get_target_lap_time", "catch"),
    Case("gap to the leader", "GAP_LEADER", "get_gap", "leader"),
    Case("gap ahead", "GAP_AHEAD", fragment="ahead"),
    Case(
        "gap with Lance Stroll",
        "GAP_TARGET",
        "get_gap",
        check=lambda r: _gap_target_check(
            r,
            text_ok=lambda t: "stroll" in t.lower()
            and "behind" in t.lower()
            and "15" in t,
        ),
    ),
    Case(
        "gap to P8",
        "GAP_TARGET",
        "get_gap",
        check=lambda r: _gap_target_check(
            r,
            text_ok=lambda t: "P8" in t and "ahead" in t.lower() and "10" in t,
        ),
    ),
    Case("gap to car 11", "GAP_TARGET", "get_gap", car="11"),
    Case("am I gaining", "GAP_TREND", "get_gap_trend", "Closing"),
    Case("car ahead last lap", "LAP_TIME_AHEAD", fragment="lap"),
    Case("where is Verstappen", "DRIVER_LOOKUP", fragment="Verstappen"),
    Case("did Verstappen change wing", "DRIVER_LOOKUP", fragment="Verstappen"),
    Case("how long was Verstappen's stop", "DRIVER_LOOKUP", fragment="seconds", car="Verstappen"),
    Case("what's our position", "CURRENT_POSITION", fragment="P"),
    Case("what strategy", "CURRENT_STRATEGY", fragment="plan"),
    Case("full plan", "CURRENT_STRATEGY", fragment="plan"),
    Case("which lap are we pitting", "PIT_WINDOW", fragment="24"),
    Case("pit again or not", "CURRENT_STRATEGY", fragment="stop"),
    Case("tell me about the stop", "CURRENT_STRATEGY", fragment="plan"),
    Case("If I pit now which position will I end up", "PIT_REJOIN", "evaluate_rejoin", "rejoin"),
    Case("undercut", "UNDERCUT_OPPORTUNITY"),
    Case("overcut", "OVERCUT_OPPORTUNITY"),
    Case("wear rear-left", "TYRE_STATUS", fragment="wear"),
    Case("how long on these tyres", "TYRE_LIFE", fragment="life"),
    Case("laps on hards", "TYRE_STATUS", fragment="hard"),
    Case("any damage", "DAMAGE_STATUS"),
    Case("wing feels fine I continue", "DAMAGE_ACK", fragment="monitor"),
    Case("fuel margin", "FUEL_STATUS", fragment="fuel"),
    Case("why yellow flag", "RACE_CONTROL"),
    Case("weather forecast", "WEATHER_FORECAST", fragment="rain"),
    Case("full race update", "FULL_UPDATE"),
    Case("I want to pit on lap 20", "DRIVER_PIT_INTENT", "plan_for_pit", "20"),
    Case("I want mediums", "DRIVER_PIT_INTENT", "plan_for_pit"),
    Case("I'm coming in", "DRIVER_PIT_INTENT", "plan_for_pit"),
    Case("metto le medie", "DRIVER_PIT_INTENT", "plan_for_pit", "Stop lap"),
    Case("which tyre now", "TYRE_CHOICE_NOW", "plan_for_pit", "Best"),
    Case("voglio le dure", "DRIVER_PIT_INTENT", "plan_for_pit", "Stop lap"),
    Case(
        "distacco con Stroll",
        "GAP_TARGET",
        "get_gap",
        check=lambda r: _gap_target_check(
            r,
            text_ok=lambda t: "stroll" in t.lower()
            and "behind" in t.lower()
            and "15" in t,
        ),
    ),
    Case("car slides on exit", "DRIVER_FEEDBACK", fragment="Logged"),
    Case("pit?", "SHOULD_BOX"),
    Case("fuel?", "FUEL_STATUS"),
    Case("box?", "SHOULD_BOX"),
    Case("", "TRANSCRIPT_GATE", check=lambda r: r["text"] is not None),
    Case(
        "Box, pit, undercut overcut tyres compound",
        "TRANSCRIPT_GATE",
        check=lambda r: r["text"] == "",
    ),
    Case("where is Verstappen", "DRIVER_LOOKUP", fragment="Verstappen", car="Verstappen"),
    Case(
        "Time difference between my last lap and the car behind's last lap?",
        "RIVAL_LAP_DELTA",
        check=lambda r: r["intent"] == "RIVAL_LAP_DELTA"
        and bool(re.search(r"\d+\.\d", str(r.get("text") or ""))),
    ),
    Case(
        "Fastest lap of the race until now?",
        "FASTEST_LAP",
        check=lambda r: "fastest lap so far" in str(r.get("text") or "").lower(),
    ),
    Case("Is he training?", "RAIN_ETA"),
    Case(
        "Give me a two-stop strategy",
        "PIT_PROPOSAL",
        check=lambda r: (
            all(bit in str(r.get("text") or "") for bit in ("11", "19", "9.6"))
            and "two-stop" in str(r.get("text") or "").lower()
        ),
    ),
    Case("when is the next stop", "NEXT_PLANNED_STOP", check=lambda r: re.search(r"\blap\s+\d+", str(r.get("text") or ""), re.I)),
    Case("box on lap 20", "DRIVER_PIT_INTENT", check=lambda r: "20" in str(r.get("text") or "")),
    Case("quiet for a lap", "TALK_CONTROL", fragment="Quiet"),
    Case(
        "Can we undercut Verstappen?",
        "UNDERCUT_OPPORTUNITY",
        check=lambda r: "verstappen" in str(r.get("text") or "").lower()
        and re.search(r"\bAn undercut\b", str(r.get("text") or "")),
    ),
    Case("should we put on the inters?", "WET_TYRE_CHOICE", fragment="inters", wet_eval=True),
    Case("inters", "WET_TYRE_CHOICE", fragment="inters", wet_eval=True),
    Case("wets", "WET_TYRE_CHOICE", fragment="wets", wet_eval=True),
    Case("what if we box for inters", "WET_TYRE_CHOICE", fragment="inters", wet_eval=True),
    Case("pit for wets", "WET_TYRE_CHOICE", fragment="wets", wet_eval=True),
    Case("is it gonna rain", "WEATHER_FORECAST", fragment="forecast", wet_eval=True),
    Case("I can see rain", "WEATHER_FORECAST", fragment="forecast", wet_eval=True),
    Case("is it training", "RAIN_ETA", wet_eval=True),
]


def build_eval_fixture() -> tuple[dict, dict]:
    plan_brief = PlanForPitToolTests()._live_brief()
    telem, brief = _synthetic_20_car(player_pos=12)
    sim = plan_brief.get("strategy") if isinstance(plan_brief.get("strategy"), dict) else {}
    best = sim.get("best") if isinstance(sim.get("best"), dict) else {}
    stops = best.get("stops") or []
    if stops:
        plan_spoken = ", ".join(f"lap {s['lap']} {s['compound_name']}" for s in stops)
    else:
        plan_spoken = "lap 24 C4, lap 42 C3"
    basis = dict(sim.get("cost_basis") or {})
    total_laps = int(basis.get("total_laps") or 53)
    basis["total_laps"] = total_laps
    brief = {
        **brief,
        "session_uid": telem["session_uid"],
        "updated_utc": utc_now_iso(),
        "lap": 19,
        "live_lap": 20,
        "action": "STAY_OUT",
        "decision_reason": "in_or_before_window",
        "strategy": {
            "available": True,
            "plan": plan_spoken,
            "stops": stops,
            "call": "STAY_OUT",
            "target_lap": 24,
            "pit_window": {"first_lap": 24, "last_lap": 28},
            "pit_loss": (brief.get("strategy") or {}).get("pit_loss") or {"pit_loss_ms": 18000},
            "best": best,
            "cost_basis": basis,
            "total_laps": total_laps,
        },
        "forecast": {
            "available": True,
            "fuel_margin_laps": 2.0,
            "tyre_laps_to_cliff": 9,
            **(plan_brief.get("forecast") if isinstance(plan_brief.get("forecast"), dict) else {}),
        },
        "gap_history": [
            {"lap": 17, "ahead_ms": 4000, "behind_ms": 3000},
            {"lap": 18, "ahead_ms": 3600, "behind_ms": 2800},
            {"lap": 19, "ahead_ms": 3200, "behind_ms": 2600},
            {"lap": 20, "ahead_ms": 2800, "behind_ms": 2400},
        ],
    }
    idx = telem["player_car_index"]
    telem["session_history_by_car"] = {
        idx: {
            "laps": [
                {"lap_number": 17, "lap_time_ms": 83120},
                {"lap_number": 18, "lap_time_ms": 82950},
                {"lap_number": 19, "lap_time_ms": 82100},
            ]
        }
    }
    telem["fuel"] = {"fuel_surplus_laps": 1.8, "remaining_laps": 1.8}
    telem["car_damage"] = {"front_left_wing": 0}
    telem["tyre_data"] = {
        "tyre_compound_actual": 18,
        "tyre_age_laps": 14,
        "tyre_wear_rl": 52,
        "tyre_wear_rr": 50,
        "tyre_wear_fl": 40,
        "tyre_wear_fr": 42,
    }
    sess = dict(telem.get("session") or {})
    sess.update(
        {
            "total_laps": total_laps,
            "session_type": 15,
            "weather": 1,
            "track_temperature": 32,
            "forecast_accuracy": 0,
            "weather_forecast": [
                {
                    "time_offset_min": 12,
                    "weather": 3,
                    "rain_percentage": 25,
                    "session_type": 15,
                }
            ],
            "safety_car_status": 0,
        }
    )
    telem["session"] = sess
    telem["weather_session_time"] = telem.get("session_time", 100.0)
    for row in telem.get("cars_progress") or []:
        if row.get("vehicle_idx") == 1:
            row["pit_lane_time_ms"] = 22340
    for row in telem["participants"]:
        if row.get("vehicle_idx") == 18:
            row["name"] = "Lance Stroll"
            row["race_number"] = 18
        if row.get("vehicle_idx") == 1:
            row["name"] = "Max Verstappen"
        if row.get("vehicle_idx") == 8:
            row["name"] = "Driver P8"
        if row.get("vehicle_idx") == 11:
            row["name"] = "Car 11"
            row["race_number"] = 11
    telem["tyre_data"]["tyre_compound_actual"] = 18
    telem["cars_compounds"] = [
        {**row, "tyre_compound_actual": 18 if row.get("index") == idx else row.get("tyre_compound_actual", 17)}
        for row in telem["cars_compounds"]
    ]
    pit_window = brief["strategy"]["pit_window"]
    brief["strategy"].update({k: v for k, v in sim.items() if k not in ("pit_window", "plan", "stops")})
    brief["strategy"]["pit_window"] = pit_window
    if not isinstance(brief["strategy"].get("stops"), list) or not brief["strategy"]["stops"]:
        brief["strategy"]["stops"] = stops or [{"lap": 24, "compound_name": "C4"}]
    brief["strategy"]["available"] = True
    brief["strategy"]["plan"] = plan_spoken
    return telem, brief


def apply_wet_eval_overlay(
    telem: dict[str, Any], brief: dict[str, Any], *, compound: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    t = dict(telem)
    b = dict(brief)
    sess = dict(t.get("session") or {})
    sess["weather_forecast"] = [
        {"time_offset_min": 5, "weather": 3, "rain_percentage": 71, "session_type": 15},
    ]
    t["session"] = sess
    strat = dict(b.get("strategy") or {})
    if compound == "wets":
        tyre = "wets"
        trace_name = "Wet"
        code = 8
        rule = "slick_to_wets"
    else:
        tyre = "inters"
        trace_name = "Intermediate"
        code = 7
        rule = "slick_to_inters"
    strat.update(
        {
            "call": "BOX",
            "call_reason": "wet_crossover",
            "box_this_lap": True,
            "recommended_tyre": tyre,
            "wet_crossover": {
                "decision": {"target_compound_name": trace_name, "call": "BOX", "target_compound": code},
                "rule": rule,
            },
        }
    )
    b["strategy"] = strat
    b["action"] = "BOX"
    return t, b


def _tool_args(tool: str, question: str, u: Any) -> dict[str, Any]:
    args = prefetch_args_for_tool(tool, question) or {}
    if tool == "get_gap":
        return infer_get_gap_args(question) or args or {"to": "leader"}
    if tool == "get_gap_trend":
        return {"target": "ahead", "laps": 4}
    if tool == "get_player_lap_history":
        if "best" in question.lower():
            return {"mode": "best", "count": 1}
        if "compare" in question.lower():
            return {"mode": "compare_last_three", "count": 3}
        return {"mode": "last", "count": 1}
    if tool == "plan_for_pit":
        pit_lap = u.lap if getattr(u, "lap", None) else None
        if pit_lap is None and "next" in question.lower():
            pit_lap = 21
        if pit_lap is None and "now" in question.lower():
            pit_lap = 21
        pit_lap = pit_lap or 20
        out = {"pit_lap": pit_lap}
        comp = getattr(u, "compound", None)
        if comp:
            out["compound"] = comp.replace(" tyres", "").replace("tyres", "").strip()
        return out
    if tool == "get_target_lap_time":
        return {"to": "ahead"}
    if tool == "evaluate_rejoin":
        return {}
    return args


def _invoke_tool(tool: str, question: str, u: Any, telem: dict, brief: dict) -> bool:
    session = ToolSession(snapshot=telem, brief=brief, question=question)
    try:
        report, _ = invoke_tool(tool, session, _tool_args(tool, question, u))
        return bool(report.available)
    except Exception:
        return False


def _tool_hint(ans_sources: list[str], expect: str | None) -> str:
    return ",".join(ans_sources)


def main() -> int:
    reset_gate_state()
    base_telem, base_brief = build_eval_fixture()
    rows: list[dict[str, Any]] = []
    for case in CASES:
        if case.intent == "TRANSCRIPT_GATE":
            reset_gate_state()
            line = evaluate_transcript_gate(case.question)
            row = {
                "question": case.question or "(empty)",
                "intent": "TRANSCRIPT_GATE",
                "text": line,
                "tool_called": "",
                "ok": line is not None,
            }
            if case.check:
                row["ok"] = case.check(row)
            rows.append(row)
            continue
        if case.wet_eval:
            comp = "wets" if "wets" in case.question.lower() and "inters" not in case.question.lower() else None
            telem, brief = apply_wet_eval_overlay(base_telem, base_brief, compound=comp)
        else:
            telem, brief = base_telem, base_brief
        ctx = build_context(telem, brief)
        u = understand(case.question)
        try:
            ans = answer_text(case.question, ctx)
            text = ans.text
            sources = list(ans.sources)
        except Exception as exc:
            text = f"ERR:{type(exc).__name__}"
            sources = []
        tool_invoke_ok = _invoke_tool(case.tool, case.question, u, telem, brief) if case.tool else True
        row = {
            "question": case.question,
            "intent": u.intent,
            "expect_intent": case.intent,
            "text": text[:160],
            "tool_called": _tool_hint(sources, case.tool),
            "tool_invoke_ok": tool_invoke_ok,
        }
        row["ok"] = case.check(row) if case.check else _default_check(row, case)
        rows.append(row)
    print("| question | intent | ok | tool | fragment |")
    print("|---|---|:---:|:---:|---|")
    for row in rows:
        q = (row.get("question") or "")[:36].replace("|", "/")
        snippet = str(row.get("text") or "")[:48]
        print(f"| {q} | {row.get('intent')} | {row.get('ok')} | {row.get('tool_called','')} | {snippet} |")
    failed = sum(1 for r in rows if not r.get("ok"))
    summary = {"cases": len(rows), "failed": failed, "passed": len(rows) - failed}
    print(json.dumps(summary, ensure_ascii=True))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())