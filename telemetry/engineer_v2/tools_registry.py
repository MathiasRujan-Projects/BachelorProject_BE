"""Read-only orchestrator tools (P6-2).

Wraps ``voice_talkback.v2.tools`` and adds §3.2 handlers. Nothing here writes
``brief.action`` or calls ``decide``, ``simulate``, or ``search_plans``.
Enabled only when callers use this registry behind ``F1_ENGINEER_V2_TOOLS=1``.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from telemetry.engineer_v2.context import RaceContextBuilder
from telemetry.engineer_v2.model_facts import merge_beside_race_facts
from telemetry.lap_builder import find_backend_dir
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.v2.contract import ToolReport
from telemetry.voice_talkback.v2 import tools as v2_tools

_V2_TOOL_NAMES = frozenset(
    name
    for name in (
        "current_race_state",
        "operational_strategy",
        "pit_window",
        "player_recent_laps",
        "opponent_recent_laps",
        "tyre_state",
        "relevant_telemetry",
        "strategy_alternatives",
        "degradation_estimate",
        "race_conditions",
        "shadow_strategy_evidence",
        "prerace_strategy_snapshot",
    )
)

_ORCHESTRATOR_TOOL_NAMES = frozenset(
    {
        "get_telemetry_snapshot",
        "get_phase5_brief",
        "get_race_facts",
        "forecast_outlook",
        "next_lap_predictions",
        "evaluate_stop_counterfactual",
        "plan_for_pit",
        "set_damage_ack",
        "weather_speech_bundle",
        "v1_bridge_answer",
    }
)

ALL_TOOL_NAMES = frozenset(_V2_TOOL_NAMES | _ORCHESTRATOR_TOOL_NAMES)


def tools_v2_enabled() -> bool:
    return (os.getenv("F1_ENGINEER_V2_TOOLS") or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class ToolSession:
    """Inputs for one read-only tool invocation."""

    snapshot: dict[str, Any] = field(default_factory=dict)
    brief: dict[str, Any] = field(default_factory=dict)
    shadow: Optional[dict[str, Any]] = None
    question: str = ""
    facts: Any = None
    bridge_timeout_s: Optional[float] = None

    def race_context(self) -> Any:
        return build_context(self.snapshot, self.brief, self.shadow)


def e0_forecast_report_path() -> Path:
    return find_backend_dir() / "reports" / "phase5_forecast_vs_persistence.json"


def forecast_beats_naive_from_e0() -> bool:
    """§7.3: forecast outlook only; never from Ridge naive keys."""
    from telemetry.engineer_v2.e0_forecast_gate import e0_gate_passed, load_e0_artifact_dict

    path = e0_forecast_report_path()
    data = load_e0_artifact_dict(path)
    if data is None:
        return False
    return e0_gate_passed(data)


def _num(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return number


def predictions_beats_naive(pred: Mapping[str, Any]) -> dict[str, Optional[bool]]:
    """Per-target Ridge vs naive fields on the brief (decision_engine publish shape)."""
    out: dict[str, Optional[bool]] = {}
    specs = (
        ("next_lap_time_ms", "naive_next_lap_time_ms", "lap_time"),
        ("next_wear_delta", "naive_next_wear_delta", "wear"),
        ("next_fuel_kg", "naive_next_fuel_kg", "fuel"),
    )
    for ridge_key, naive_key, label in specs:
        ridge = _num(pred.get(ridge_key))
        naive = _num(pred.get(naive_key))
        if ridge is None or naive is None:
            out[label] = None
            continue
        if label == "lap_time":
            out[label] = ridge <= naive
        elif label == "wear":
            out[label] = abs(ridge) <= abs(naive)
        else:
            out[label] = ridge <= naive
    return out


def _predictions_block(brief: Mapping[str, Any]) -> dict[str, Any]:
    top = brief.get("predictions")
    if isinstance(top, dict) and top:
        return dict(top)
    decision = brief.get("decision")
    if isinstance(decision, dict):
        nested = decision.get("predictions")
        if isinstance(nested, dict):
            return dict(nested)
    return {}


def _orch_report(
    session: ToolSession,
    name: str,
    *,
    available: bool,
    source: str,
    result: Optional[dict[str, Any]] = None,
    error: Optional[str] = None,
) -> ToolReport:
    ctx = session.race_context()
    basis = {
        "session_uid": getattr(ctx, "session_uid", None),
        "live_lap": getattr(ctx, "live_lap", None),
        "completed_lap": getattr(ctx, "completed_lap", None),
        "decision_fresh": getattr(ctx, "decision_fresh", None),
        "decision_age_s": getattr(ctx, "decision_age_s", None),
    }
    return ToolReport(
        name=name,
        available=available,
        source=source,
        session_uid=getattr(ctx, "session_uid", None),
        basis=basis,
        result=result or {},
        error=error,
    )


def _sanitize_snapshot(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    blocked = frozenset({"openai_api_key", "open_ai_api_key", "api_key", "authorization", "xi-api-key"})
    out: dict[str, Any] = {}
    for key, value in snapshot.items():
        if str(key).lower() in blocked:
            continue
        out[key] = value
    return out


def get_telemetry_snapshot(session: ToolSession) -> ToolReport:
    snap = _sanitize_snapshot(session.snapshot)
    return _orch_report(
        session,
        "get_telemetry_snapshot",
        available=bool(snap),
        source="live_udp",
        result={"snapshot": snap},
    )


def get_phase5_brief(session: ToolSession) -> ToolReport:
    brief = dict(session.brief) if isinstance(session.brief, dict) else {}
    return _orch_report(
        session,
        "get_phase5_brief",
        available=bool(brief),
        source="phase5" if brief.get("action") is not None else "missing",
        result={"brief": brief},
    )


def set_damage_ack_tool(session: ToolSession, args: Optional[Mapping[str, Any]] = None) -> ToolReport:
    from telemetry.phase5_damage import set_damage_ack

    params = dict(args or {})
    ack = params.get("ack", True)
    if isinstance(ack, str):
        ack = ack.strip().lower() not in ("0", "false", "no", "off")
    snapshot = session.snapshot if isinstance(session.snapshot, dict) else {}
    set_damage_ack(snapshot.get("session_uid"), snapshot.get("player_car_index"), ack=bool(ack))
    return _orch_report(
        session,
        "set_damage_ack",
        available=True,
        source="conversation",
        result={"damage_ack": bool(ack)},
    )


def get_race_facts(session: ToolSession) -> ToolReport:
    builder = RaceContextBuilder()
    race = builder.build(session.snapshot, session.brief, session.shadow)
    composed = merge_beside_race_facts(
        race,
        brief=session.brief,
        telemetry=session.snapshot,
        shadow=session.shadow,
    )
    return _orch_report(
        session,
        "get_race_facts",
        available=race.lifecycle_phase == "live_confirmed",
        source="engineer_v2",
        result=composed.public(),
        error=None if race.lifecycle_phase == "live_confirmed" else "not live_confirmed",
    )


def forecast_outlook(session: ToolSession) -> ToolReport:
    brief = session.brief if isinstance(session.brief, dict) else {}
    forecast = brief.get("forecast") if isinstance(brief.get("forecast"), dict) else {}
    ctx = session.race_context()
    available = bool(forecast.get("available") and ctx.decision_fresh)
    result = {
        "beats_naive": forecast_beats_naive_from_e0(),
        "evaluation_note": "beats_naive from E0 report only",
        "tyre_laps_to_cliff": forecast.get("tyre_laps_to_cliff"),
        "wear_rate_pct": forecast.get("wear_rate_pct"),
        "slope_ms_per_lap": forecast.get("slope_ms_per_lap"),
        "fuel_margin_laps": forecast.get("fuel_margin_laps"),
        "fuel_laps_left": forecast.get("fuel_laps_left"),
        "decision_fresh": bool(ctx.decision_fresh),
    }
    return _orch_report(
        session,
        "forecast_outlook",
        available=available,
        source="phase5_forecast" if available else "missing",
        result=result,
        error=None if available else "forecast unavailable or brief stale",
    )


def next_lap_predictions(session: ToolSession) -> ToolReport:
    brief = session.brief if isinstance(session.brief, dict) else {}
    pred = _predictions_block(brief)
    ctx = session.race_context()
    available = bool(pred and ctx.decision_fresh)
    by_target = predictions_beats_naive(pred) if pred else {}
    beats_labels = ("lap_time", "wear", "fuel")
    beats = bool(by_target) and all(by_target.get(label) is True for label in beats_labels)
    result = {
        "predictions": {k: pred.get(k) for k in pred},
        "naive_next_lap_time_ms": pred.get("naive_next_lap_time_ms"),
        "naive_next_wear_delta": pred.get("naive_next_wear_delta"),
        "naive_next_fuel_kg": pred.get("naive_next_fuel_kg"),
        "beats_naive_by_target": by_target,
        "beats_naive": beats,
        "model_name": pred.get("model_name"),
    }
    return _orch_report(
        session,
        "next_lap_predictions",
        available=available,
        source="phase4_ridge" if pred.get("model_name") else "missing",
        result=result,
        error=None if available else "predictions unavailable or brief stale",
    )


def plan_for_pit_tool(session: ToolSession, args: Mapping[str, Any]) -> ToolReport:
    import importlib

    sim_mod = importlib.import_module("telemetry.strategy_sim")
    plan_for_pit = sim_mod.plan_for_pit
    plan_for_pit_state_from_sim = sim_mod.plan_for_pit_state_from_sim

    try:
        pit_lap = int(args.get("pit_lap") or args.get("lap"))
    except (TypeError, ValueError):
        return _orch_report(
            session,
            "plan_for_pit",
            available=False,
            source="error",
            error="pit_lap is required",
        )
    compound = args.get("compound")
    try:
        compound_code = None if compound is None else int(compound)
    except (TypeError, ValueError):
        compound_code = None
    sim = (session.brief or {}).get("strategy_sim")
    if not isinstance(sim, dict):
        sim_root = session.brief or {}
        sim = sim_root.get("sim") if isinstance(sim_root.get("sim"), dict) else None
    state_blob = (sim or {}).get("state")
    if not isinstance(sim, dict) or not isinstance(state_blob, dict):
        return _orch_report(
            session,
            "plan_for_pit",
            available=False,
            source="missing_sim",
            error="phase 5 sim snapshot missing from brief",
        )
    from telemetry.strategy_model import LiveState, load_prior

    try:
        prior = load_prior()
        live = LiveState(
            session_uid=0,
            lap_number=int(sim.get("lap_number") or 0),
            softness=None,
            track_temperature=None,
            tyre_age_at_start=float(state_blob.get("tyre_age_at_start") or state_blob.get("wear_end_pct") or 0),
            anchor_ms=float((sim.get("cost_basis") or {}).get("anchor_ms") or 90000),
            anchor_age=float((sim.get("cost_basis") or {}).get("anchor_age") or 0),
            anchor_fuel_mid_kg=50.0,
            slope_ms_per_lap=float(state_blob.get("slope_ms_per_lap") or 0),
            slope_prior_ms=float(state_blob.get("slope_ms_per_lap") or 0),
            slope_observed_ms=None,
            n_slope_laps=int(state_blob.get("n_slope_laps") or 0),
            wear_end_pct=state_blob.get("wear_end_pct"),
            wear_rate_pct=float(state_blob.get("wear_rate_pct") or 0),
            wear_prior_pct=float(state_blob.get("wear_rate_pct") or 0),
            n_wear_laps=0,
            fuel_end_kg=state_blob.get("fuel_end_kg"),
            fuel_rate_kg=None,
        )
    except Exception as exc:
        return _orch_report(session, "plan_for_pit", available=False, source="error", error=str(exc))
    pstate = plan_for_pit_state_from_sim(sim, live, prior)
    if pstate is None:
        return _orch_report(session, "plan_for_pit", available=False, source="insufficient", error="sim not costable")
    result = plan_for_pit(pstate, pit_lap, compound=compound_code)
    return _orch_report(
        session,
        "plan_for_pit",
        available=bool(result.get("available")),
        source="phase5_sim",
        result=result,
        error=None if result.get("available") else str(result.get("reason")),
    )


def evaluate_stop_counterfactual(session: ToolSession, args: Mapping[str, Any]) -> ToolReport:
    from telemetry.voice_talkback.counterfactual import evaluate_proposal

    try:
        lap = int(args.get("lap"))
    except (TypeError, ValueError):
        return _orch_report(
            session,
            "evaluate_stop_counterfactual",
            available=False,
            source="error",
            error="lap is required",
        )
    compound = args.get("compound")
    two_stop = bool(args.get("two_stop"))
    ctx = session.race_context()
    evaluation = evaluate_proposal(
        ctx,
        lap,
        compound=str(compound) if compound is not None else None,
        two_stop=two_stop,
    )
    return _orch_report(
        session,
        "evaluate_stop_counterfactual",
        available=evaluation.get("status") not in (None, "error"),
        source="counterfactual",
        result=evaluation,
        error=None if evaluation.get("status") != "error" else str(evaluation.get("warnings")),
    )


def weather_speech_bundle(session: ToolSession, args: Mapping[str, Any]) -> ToolReport:
    from telemetry.engineer_v2.weather_speech import snap_from_value, speak_weather_answer
    from telemetry.weather_snapshot import snapshot_from_telemetry

    question = str(args.get("question") or session.question or "weather")
    built = snapshot_from_telemetry(session.snapshot)
    snap = snap_from_value(built) if built else None
    if snap is None:
        snap = snap_from_value(session.snapshot.get("weather_snapshot"))
    text = speak_weather_answer(question, snap) if snap else None
    return _orch_report(
        session,
        "weather_speech_bundle",
        available=bool(text),
        source="live_udp" if snap else "missing",
        result={"spoken": text, "snapshot": snap or {}},
        error=None if text else "no fresh weather snapshot",
    )


def v1_bridge_answer(session: ToolSession, args: Mapping[str, Any]) -> ToolReport:
    from telemetry.engineer_v2.v1_bridge import bridge_question

    question = str(args.get("question") or session.question or "").strip()
    if not question:
        return _orch_report(
            session,
            "v1_bridge_answer",
            available=False,
            source="error",
            error="question required",
        )
    budget = session.bridge_timeout_s
    timeout: Optional[float] = None
    if args.get("timeout_s") is not None:
        try:
            timeout = float(args["timeout_s"])
        except (TypeError, ValueError):
            timeout = None
    if budget is not None:
        budget_f = max(0.0, float(budget))
        timeout = budget_f if timeout is None else min(timeout, budget_f)
    ctx = session.race_context()
    if session.facts is not None:
        facts = session.facts
    else:
        builder = RaceContextBuilder()
        race = builder.build(session.snapshot, session.brief, session.shadow)
        facts = merge_beside_race_facts(
            race,
            brief=session.brief,
            telemetry=session.snapshot,
            shadow=session.shadow,
        )
    text = bridge_question(question, ctx, facts, timeout_s=timeout)
    return _orch_report(
        session,
        "v1_bridge_answer",
        available=bool(text),
        source="v1_bridge",
        result={"text": text, "timeout_s": timeout},
        error=None if text else "v1 bridge unavailable",
    )


_V2_HANDLERS: dict[str, Callable[[Any], ToolReport]] = {
    "current_race_state": v2_tools.current_race_state,
    "operational_strategy": v2_tools.operational_strategy,
    "pit_window": v2_tools.pit_window,
    "player_recent_laps": v2_tools.player_recent_laps,
    "opponent_recent_laps": v2_tools.opponent_recent_laps,
    "tyre_state": v2_tools.tyre_state,
    "relevant_telemetry": v2_tools.relevant_telemetry,
    "strategy_alternatives": v2_tools.strategy_alternatives,
    "degradation_estimate": v2_tools.degradation_estimate,
    "race_conditions": v2_tools.race_conditions,
    "shadow_strategy_evidence": v2_tools.shadow_strategy_evidence,
    "prerace_strategy_snapshot": v2_tools.prerace_strategy_snapshot,
}

_ORCH_HANDLERS: dict[str, Callable[..., ToolReport]] = {
    "get_telemetry_snapshot": get_telemetry_snapshot,
    "get_phase5_brief": get_phase5_brief,
    "get_race_facts": get_race_facts,
    "forecast_outlook": forecast_outlook,
    "next_lap_predictions": next_lap_predictions,
    "evaluate_stop_counterfactual": evaluate_stop_counterfactual,
    "plan_for_pit": plan_for_pit_tool,
    "set_damage_ack": set_damage_ack_tool,
    "weather_speech_bundle": weather_speech_bundle,
    "v1_bridge_answer": v1_bridge_answer,
}


def invoke_tool(name: str, session: ToolSession, args: Optional[Mapping[str, Any]] = None) -> tuple[ToolReport, float]:
    """Run one tool and return ``(report, latency_ms)``."""
    started = time.perf_counter()
    params = dict(args or {})
    if name in _V2_HANDLERS:
        ctx = session.race_context()
        report = _V2_HANDLERS[name](ctx)
    elif name in _ORCH_HANDLERS:
        handler = _ORCH_HANDLERS[name]
        if name in ("evaluate_stop_counterfactual", "plan_for_pit", "weather_speech_bundle", "v1_bridge_answer"):
            report = handler(session, params)
        else:
            report = handler(session)
    else:
        report = ToolReport(
            name=name,
            available=False,
            source="error",
            session_uid=None,
            basis={},
            result={},
            error="unknown_tool",
        )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return report, elapsed_ms


def collect_all_tools(session: ToolSession) -> list[tuple[ToolReport, float]]:
    """Invoke every catalog tool once (tests and prefetch warm-cache)."""
    out: list[tuple[ToolReport, float]] = []
    for name in sorted(ALL_TOOL_NAMES):
        out.append(invoke_tool(name, session, {}))
    return out


def tool_report_for_trace(report: ToolReport, *, args: Optional[dict[str, Any]] = None, latency_ms: float = 0.0) -> dict[str, Any]:
    """Map a :class:`ToolReport` into §4.1 ``tools_called`` row shape."""
    public = report.public()
    return {
        "name": public["name"],
        "args": dict(args or {}),
        "latency_ms": round(float(latency_ms), 3),
        "available": public["available"],
        "basis": public.get("basis") or {},
        "result": public.get("result") or {},
        "error": public.get("error"),
    }


__all__ = [
    "ALL_TOOL_NAMES",
    "ToolSession",
    "collect_all_tools",
    "e0_forecast_report_path",
    "forecast_beats_naive_from_e0",
    "invoke_tool",
    "predictions_beats_naive",
    "tool_report_for_trace",
    "tools_v2_enabled",
]