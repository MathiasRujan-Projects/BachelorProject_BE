"""Execute P6-9 scenarios (dry-run manifest or capped live stack)."""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import median
from typing import Any, Callable, Mapping, Optional, Sequence

from telemetry.engineer_v2.contract import Dialogue
from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs, load_mock_session
from telemetry.engineer_v2.model_facts import merge_beside_race_facts
from telemetry.engineer_v2.p6_live_eval import P6_LIVE_EVAL_SCHEMA, live_eval_enabled
from telemetry.engineer_v2.p6_live_eval_budget import LiveEvalBudget, LiveEvalCaps, live_eval_caps_from_env
from telemetry.engineer_v2.turn import live_llm_cap_s
from telemetry.engineer_v2.trace import append_trace_record

Scenario = dict[str, Any]


def default_live_eval_scenarios() -> tuple[Scenario, ...]:
    return (
        {
            "id": "driver_tyre_tools",
            "kind": "driver_tools",
            "question": "How are the tyres holding up?",
            "llm_bypass": False,
        },
        {
            "id": "driver_gap_compound",
            "kind": "driver_tools",
            "question": "What's the gap ahead and is the wear on the rears?",
            "llm_bypass": False,
        },
        {
            "id": "critical_safety_car",
            "kind": "critical_rules",
            "frame_index": 1,
            "llm_bypass": True,
            "note": "Safety / SC lines use rules + recorded templates; OpenAI not used.",
        },
        {
            "id": "proactive_p6_shadow",
            "kind": "proactive_p6",
            "llm_bypass": False,
            "note": "P6 shadow tick + optional proactive variant picker.",
        },
        {
            "id": "tts_smoke",
            "kind": "tts",
            "text": "Tyres look good, stay out.",
            "llm_bypass": True,
        },
    )


def latency_percentiles(values: Sequence[float]) -> dict[str, Optional[float]]:
    seq = sorted(float(v) for v in values if v is not None)
    if not seq:
        return {"p50": None, "p95": None}
    p50 = median(seq)
    idx = max(0, min(len(seq) - 1, int(round(0.95 * (len(seq) - 1)))))
    return {"p50": round(p50, 3), "p95": round(seq[idx], 3)}


def load_p6_live_eval_env() -> None:
    """Load keys via existing dotenv paths (never logged)."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    from telemetry.lap_builder import find_backend_dir

    backend = find_backend_dir()
    load_dotenv(backend / ".env")
    load_dotenv(backend.parent / "ElevenLabs-Radio" / ".env")


OpenAiFn = Callable[..., tuple[dict[str, Any], float]]
TtsFn = Callable[[str], tuple[int, float]]


@dataclass
class LiveEvalGateways:
    openai_chat: Optional[OpenAiFn] = None
    tts_synthesize: Optional[TtsFn] = None


def _mock_context(frame_index: int = 2) -> tuple[Any, dict, dict, Any]:
    from telemetry.engineer_v2.turn import _ReplyFacts

    frames = load_mock_session()["frames"]
    idx = max(0, min(len(frames) - 1, int(frame_index)))
    telemetry, brief, shadow = frame_inputs(frames[idx])
    built = RaceContextBuilder().build(telemetry, brief, shadow)
    composed = merge_beside_race_facts(built, brief=brief, telemetry=telemetry, shadow=shadow)
    return _ReplyFacts(composed), telemetry, brief, shadow


def _run_driver_tools(
    scenario: Scenario,
    *,
    budget: LiveEvalBudget,
    gateways: LiveEvalGateways,
    write_trace: bool,
) -> dict[str, Any]:
    from telemetry.engineer_v2.llm_openai import OpenAiLlmConfig, OpenAiLlmProvider, api_key
    from telemetry.engineer_v2.tool_orchestrator import OpenAiToolController, run_tool_turn

    question = str(scenario.get("question") or "")
    facts, telemetry, brief, shadow = _mock_context(int(scenario.get("frame_index") or 2))
    stages: dict[str, float] = {}
    turn_started = time.perf_counter()
    provider = OpenAiLlmProvider(OpenAiLlmConfig(timeout_s=live_llm_cap_s()))
    controller = OpenAiToolController(provider)
    import telemetry.engineer_v2.llm_openai as llm_openai_mod

    original_post = llm_openai_mod._post_json

    def budgeted_post(body, key, timeout):
        model = str(body.get("model") or provider._config.resolved_model())
        max_tok = int(body.get("max_tokens") or 512)
        est_prompt = max(256, len(json.dumps(body, default=str)) // 4)
        reason = budget.preflight_openai(
            prompt_tokens=est_prompt,
            completion_tokens=max_tok,
            model=model,
        )
        if reason:
            budget.abort(reason)
            raise RuntimeError(f"live_eval_cap:{reason}")
        if gateways.openai_chat is not None:
            payload, ms = gateways.openai_chat(body, key, timeout)
        elif api_key():
            payload, ms = original_post(body, key, timeout)
        else:
            raise RuntimeError("openai_not_configured")
        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        budget.record_openai(
            model=model,
            prompt_tokens=int(usage.get("prompt_tokens") or est_prompt),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=ms,
            role="tool_round",
        )
        return payload, ms

    llm_openai_mod._post_json = budgeted_post  # type: ignore[assignment]
    try:
        result = run_tool_turn(
            question,
            facts,
            telemetry,
            brief=brief,
            shadow=shadow,
            dialogue=Dialogue(),
            deadline_s=live_llm_cap_s(),
            controller=controller,
            write_trace=write_trace,
        )
    finally:
        llm_openai_mod._post_json = original_post
    stages["tool_orchestrator_ms"] = (time.perf_counter() - turn_started) * 1000.0
    spoken = result.text if result else ""
    return {
        "scenario_id": scenario["id"],
        "kind": scenario["kind"],
        "spoken_text": spoken,
        "fallback_reason": getattr(result, "fallback_reason", None),
        "llm_bypass": False,
        "stages_ms": stages,
        "e2e_ms": (time.perf_counter() - turn_started) * 1000.0,
    }


def _run_critical_rules(scenario: Scenario) -> dict[str, Any]:
    from telemetry.engineer_v2.policy import decide

    started = time.perf_counter()
    facts, telemetry, brief, shadow = _mock_context(int(scenario.get("frame_index") or 1))
    rows = decide(None, facts, Dialogue(), ptt_down=False)
    text = rows[0].text if rows else ""
    return {
        "scenario_id": scenario["id"],
        "kind": scenario["kind"],
        "spoken_text": text,
        "llm_bypass": True,
        "critical_rules_only": True,
        "e2e_ms": (time.perf_counter() - started) * 1000.0,
        "stages_ms": {"policy_ms": (time.perf_counter() - started) * 1000.0},
    }


def _proactive_sim_rows() -> list[dict[str, Any]]:
    return [
        {
            "name": "strategy_alternatives",
            "available": True,
            "basis": {"decision_fresh": True},
            "result": {"alternative_loss_s": 2.4, "plan": "lap 35 C4", "alternative": "lap 32 C4"},
        }
    ]


def _run_proactive_p6(scenario: Scenario, *, write_trace: bool) -> dict[str, Any]:
    from telemetry.engineer_v2.p6_tick import run_p6_tick

    started = time.perf_counter()
    facts, _telemetry, _brief, _shadow = _mock_context(2)
    rows = _proactive_sim_rows()
    result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, shadow=True)
    if result is not None and write_trace:
        append_trace_record(result.trace_record)
    spoken = result.spoken_text if result else ""
    return {
        "scenario_id": scenario["id"],
        "kind": scenario["kind"],
        "spoken_text": spoken,
        "llm_bypass": False,
        "e2e_ms": (time.perf_counter() - started) * 1000.0,
        "stages_ms": {"p6_tick_ms": (time.perf_counter() - started) * 1000.0},
    }


def _run_tts(
    scenario: Scenario,
    *,
    budget: LiveEvalBudget,
    gateways: LiveEvalGateways,
) -> dict[str, Any]:
    text = str(scenario.get("text") or "")
    started = time.perf_counter()
    stages: dict[str, float] = {}
    if gateways.tts_synthesize is None:
        return {
            "scenario_id": scenario["id"],
            "kind": scenario["kind"],
            "llm_bypass": True,
            "skipped": "no_tts_gateway",
            "e2e_ms": 0.0,
            "stages_ms": stages,
        }
    reason = budget.preflight_elevenlabs(char_count=len(text))
    if reason:
        budget.abort(reason)
        return {"scenario_id": scenario["id"], "aborted": reason, "llm_bypass": True}
    chars, ms = gateways.tts_synthesize(text)
    budget.record_elevenlabs(char_count=chars, latency_ms=ms)
    stages["tts_ms"] = ms
    return {
        "scenario_id": scenario["id"],
        "kind": scenario["kind"],
        "tts_chars": chars,
        "llm_bypass": True,
        "e2e_ms": (time.perf_counter() - started) * 1000.0,
        "stages_ms": stages,
    }


def run_p6_live_eval(
    *,
    live: bool,
    caps: Optional[LiveEvalCaps] = None,
    gateways: Optional[LiveEvalGateways] = None,
    scenarios: Optional[Sequence[Scenario]] = None,
    wall_started: Optional[float] = None,
) -> dict[str, Any]:
    """Dry-run builds manifest; live runs capped scenarios when enabled."""
    caps = caps or live_eval_caps_from_env()
    wall_started = wall_started if wall_started is not None else time.perf_counter()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if live and not live_eval_enabled():
        return {
            "schema": P6_LIVE_EVAL_SCHEMA,
            "generated_at_utc": now,
            "dry_run": False,
            "error": "F1_P6_LIVE_EVAL not set",
        }
    if not live:
        from telemetry.engineer_v2.p6_live_eval import build_p6_live_eval_manifest

        payload = build_p6_live_eval_manifest(dry_run=True)
        payload["caps"] = caps.__dict__
        payload["scenarios"] = list(scenarios or default_live_eval_scenarios())
        return payload

    os.environ.setdefault("F1_PG_ENABLED", "0")
    os.environ.setdefault("F1_RADIO_PLANNER", "rules")
    os.environ.setdefault("F1_ENGINEER_V2_TOOLS", "1")
    os.environ.setdefault("F1_ENGINEER_V2_LLM", "openai")
    os.environ.setdefault("F1_ENGINEER_V2_P6_SHADOW", "1")

    budget = LiveEvalBudget(caps=caps)
    gateways = gateways or LiveEvalGateways()
    scenario_list = list(scenarios or default_live_eval_scenarios())[: caps.max_turns]
    turns: list[dict[str, Any]] = []
    e2e_samples: list[float] = []

    for scenario in scenario_list:
        if budget.aborted_reason:
            break
        elapsed = time.perf_counter() - wall_started
        if elapsed > caps.max_wall_s:
            budget.abort("max_wall_s")
            break
        kind = str(scenario.get("kind") or "")
        if kind == "driver_tools":
            turn = _run_driver_tools(scenario, budget=budget, gateways=gateways, write_trace=True)
        elif kind == "critical_rules":
            turn = _run_critical_rules(scenario)
        elif kind == "proactive_p6":
            turn = _run_proactive_p6(scenario, write_trace=True)
        elif kind == "tts":
            turn = _run_tts(scenario, budget=budget, gateways=gateways)
        else:
            turn = {"scenario_id": scenario.get("id"), "skipped": f"unknown_kind:{kind}"}
        turns.append(turn)
        if turn.get("e2e_ms") is not None:
            e2e_samples.append(float(turn["e2e_ms"]))

    return {
        "schema": P6_LIVE_EVAL_SCHEMA,
        "generated_at_utc": now,
        "dry_run": False,
        "live_eval_enabled": True,
        "caps": caps.__dict__,
        "usage": {
            "openai_calls": budget.openai_calls,
            "elevenlabs_calls": budget.elevenlabs_calls,
            "total_est_usd": round(budget.total_usd, 8),
            "calls": budget.call_log,
        },
        "aborted_reason": budget.aborted_reason,
        "turns": turns,
        "latency": {
            "e2e_ms": latency_percentiles(e2e_samples),
        },
        "critical_llm_bypass_turns": [t["scenario_id"] for t in turns if t.get("llm_bypass")],
        "price_table_note": "OpenAI: llm_openai._PRICE_PER_MILLION_TOKENS; TTS: F1_ENGINEER_V2_TTS_USD_PER_CHAR",
    }


__all__ = [
    "LiveEvalGateways",
    "default_live_eval_scenarios",
    "latency_percentiles",
    "load_p6_live_eval_env",
    "run_p6_live_eval",
]