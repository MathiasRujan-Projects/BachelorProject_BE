"""Execute P6-9 scenarios (dry-run manifest or capped live stack).

``e2e_first_audio_ms`` in dry-run / mock-gateway runs is orchestration wall
plus mocked TTS time, **not** real speech-to-first-byte latency. Use capped
live eval on hardware with real keys for that. ``F1_HTTP_REUSE`` enables
OpenAI HTTP keep-alive only (see ``telemetry/http_reuse.py``); ElevenLabs
still uses per-request ``urllib`` in ``voice_talkback/synth.py``.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from statistics import median
from typing import Any, Callable, Mapping, Optional, Sequence

from telemetry.engineer_v2.contract import Dialogue
from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs, load_mock_session
from telemetry.engineer_v2.model_facts import merge_beside_race_facts
from telemetry.engineer_v2.p6_live_eval import P6_LIVE_EVAL_SCHEMA, live_eval_enabled
from telemetry.engineer_v2.p6_live_eval_budget import (
    LiveEvalBudget,
    LiveEvalCaps,
    P6_LIVE_PRICE_TABLE_DOC,
    live_eval_caps_from_env,
)
from telemetry.engineer_v2.p6_live_eval_fixtures import (
    proactive_eval_model,
    proactive_picker_facts,
    proactive_picker_tool_rows,
    race_facts_for_frame,
)
from telemetry.engineer_v2.turn import live_llm_cap_s
from telemetry.engineer_v2.p6_live_eval_trace import enrich_trace_tts
from telemetry.engineer_v2.trace import append_trace_record

Scenario = dict[str, Any]
PRIORITY_CRITICAL = 40
_STAGE_KEYS = (
    "tool_orchestrator_wall_ms",
    "tool_exec_ms",
    "llm_ms",
    "policy_ms",
    "p6_tick_ms",
    "tts_ms",
    "tts_first_byte_ms",
    "e2e_ms",
    "e2e_first_audio_ms",
)


def default_live_eval_scenarios() -> tuple[Scenario, ...]:
    return (
        {
            "id": "critical_safety_car",
            "kind": "critical_rules",
            "prev_frame_index": 2,
            "frame_index": 3,
        },
        {
            "id": "driver_tyre_tools",
            "kind": "driver_tools",
            "frame_index": 2,
            "question": "How are the tyres holding up?",
        },
        {
            "id": "proactive_p6_picker",
            "kind": "proactive_p6",
            "frame_index": 2,
        },
        {
            "id": "driver_gap_compound",
            "kind": "driver_tools",
            "frame_index": 2,
            "question": "What's the gap ahead and rear tyre wear?",
        },
    )


def latency_percentiles(values: Sequence[float]) -> dict[str, Optional[float]]:
    seq = sorted(float(v) for v in values if v is not None)
    if not seq:
        return {"p50": None, "p95": None}
    p50 = median(seq)
    idx = max(0, min(len(seq) - 1, int(round(0.95 * (len(seq) - 1)))))
    return {"p50": round(p50, 3), "p95": round(seq[idx], 3)}


def summarize_stage_latencies(turns: Sequence[dict[str, Any]]) -> dict[str, dict[str, Optional[float]]]:
    buckets: dict[str, list[float]] = {k: [] for k in _STAGE_KEYS}
    for turn in turns:
        stages = turn.get("stages_ms") or {}
        for key in _STAGE_KEYS:
            if key in stages and stages[key] is not None:
                buckets[key].append(float(stages[key]))
        if turn.get("e2e_ms") is not None:
            buckets["e2e_ms"].append(float(turn["e2e_ms"]))
    return {key: latency_percentiles(vals) for key, vals in buckets.items()}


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


def elevenlabs_configured() -> bool:
    from telemetry.radio_delivery import voice_decision

    return bool(voice_decision().get("allow_tts"))


OpenAiFn = Callable[..., tuple[dict[str, Any], float]]
TtsFn = Callable[[str], tuple[int, float]]


@dataclass
class LiveEvalGateways:
    openai_chat: Optional[OpenAiFn] = None
    tts_synthesize: Optional[TtsFn] = None


@dataclass
class _BudgetedHttp:
    budget: LiveEvalBudget
    gateways: LiveEvalGateways
    _original_post: Any = field(default=None, repr=False)

    def install(self) -> None:
        import telemetry.engineer_v2.llm_openai as llm_openai_mod

        if self._original_post is None:
            self._original_post = llm_openai_mod._post_json
        llm_openai_mod._post_json = self._budgeted_post  # type: ignore[assignment]

    def restore(self) -> None:
        if self._original_post is None:
            return
        import telemetry.engineer_v2.llm_openai as llm_openai_mod

        llm_openai_mod._post_json = self._original_post

    def _budgeted_post(self, body: dict[str, Any], key: str, timeout: float) -> tuple[dict[str, Any], float]:
        from telemetry.engineer_v2.llm_openai import OpenAiLlmConfig, api_key

        model = str(body.get("model") or OpenAiLlmConfig().resolved_model())
        max_tok = int(body.get("max_tokens") or 512)
        est_prompt = max(256, len(json.dumps(body, default=str)) // 4)
        reason = self.budget.preflight_openai(
            prompt_tokens=est_prompt,
            completion_tokens=max_tok,
            model=model,
        )
        if reason:
            self.budget.abort(reason)
            raise RuntimeError(f"live_eval_cap:{reason}")
        role = "proactive_phrase" if body.get("response_format") else "tool_round"
        if self.gateways.openai_chat is not None:
            payload, ms = self.gateways.openai_chat(body, key, timeout)
        elif api_key():
            assert self._original_post is not None
            payload, ms = self._original_post(body, key, timeout)
        else:
            raise RuntimeError("openai_not_configured")
        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        self.budget.record_openai(
            model=model,
            prompt_tokens=int(usage.get("prompt_tokens") or est_prompt),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=ms,
            role=role,
        )
        return payload, ms


def _real_tts_gateway(_budget: LiveEvalBudget) -> TtsFn:
    """Synth-only gateway; :func:`synthesize_spoken_line` owns caps and billing."""
    from telemetry.engineer_v2.tts_log import InstrumentedRadioSynthesizer

    synth = InstrumentedRadioSynthesizer()

    def _fn(text: str) -> tuple[int, float]:
        synth.synthesize_tts(text)
        rec = synth.last_record
        if rec is None:
            return len(text), 0.0
        return rec.tts_chars, rec.tts_ms

    return _fn


def _synthesize_chunks(
    chunks: Sequence[str],
    *,
    budget: LiveEvalBudget,
    fn: TtsFn,
) -> tuple[int, float, float, float]:
    """One ElevenLabs call per chunk; returns total chars, tts ms, first-byte ms, est USD."""
    total_chars = 0
    total_ms = 0.0
    total_est = 0.0
    first_byte_ms = 0.0
    for index, chunk in enumerate(chunks):
        chunk_text = " ".join(str(chunk or "").split())
        if not chunk_text:
            continue
        reason = budget.preflight_elevenlabs(char_count=len(chunk_text))
        if reason:
            budget.abort(reason)
            raise RuntimeError(f"live_eval_cap:{reason}")
        log_start = len(budget.call_log)
        _chars, ms = fn(chunk_text)
        budget.record_elevenlabs(char_count=int(_chars), latency_ms=float(ms))
        chunk_est = sum(
            float(row.get("est_cost_usd") or 0.0)
            for row in budget.call_log[log_start:]
            if row.get("provider") == "elevenlabs"
        )
        total_chars += int(_chars)
        total_ms += float(ms)
        total_est += chunk_est
        if index == 0:
            first_byte_ms = float(ms)
    return total_chars, total_ms, first_byte_ms, total_est


def synthesize_spoken_line(
    text: str,
    *,
    budget: LiveEvalBudget,
    gateways: LiveEvalGateways,
    live: bool,
    orchestration_ms: float = 0.0,
) -> dict[str, Any]:
    from telemetry.engineer_v2.radio_sentence import tts_chunks

    spoken = " ".join(str(text or "").split())
    if not spoken:
        return {}
    if not live:
        return {"skipped": "dry_run"}
    fn = gateways.tts_synthesize
    if fn is None:
        if elevenlabs_configured():
            fn = _real_tts_gateway(budget)
        else:
            return {"skipped": "missing_config"}
    chunks = tts_chunks(spoken) or (spoken,)
    try:
        chars, ms, first_byte_ms, est = _synthesize_chunks(chunks, budget=budget, fn=fn)
    except RuntimeError as exc:
        if str(exc).startswith("live_eval_cap:"):
            return {"aborted": budget.aborted_reason}
        raise
    stages = {"tts_ms": ms, "tts_first_byte_ms": first_byte_ms}
    return {
        "tts_chars": chars,
        "stages_ms": stages,
        "est_cost_usd": est,
        "e2e_first_audio_ms": orchestration_ms + float(first_byte_ms),
    }


def _llm_ms_since(budget: LiveEvalBudget, start_idx: int) -> float:
    return sum(
        float(row.get("latency_ms") or 0.0)
        for row in budget.call_log[start_idx:]
        if row.get("provider") == "openai"
    )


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
    live: bool,
    write_trace: bool,
) -> dict[str, Any]:
    from telemetry.engineer_v2.llm_openai import OpenAiLlmConfig, OpenAiLlmProvider
    from telemetry.engineer_v2.tool_orchestrator import OpenAiToolController, run_tool_turn

    question = str(scenario.get("question") or "")
    facts, telemetry, brief, shadow = _mock_context(int(scenario.get("frame_index") or 2))
    turn_started = time.perf_counter()
    log_start = len(budget.call_log)
    provider = OpenAiLlmProvider(OpenAiLlmConfig(timeout_s=live_llm_cap_s()))
    controller = OpenAiToolController(provider)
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
            write_trace=False,
        )
    except RuntimeError as exc:
        if str(exc).startswith("live_eval_cap:"):
            return {"scenario_id": scenario["id"], "kind": scenario["kind"], "aborted": budget.aborted_reason}
        raise
    timings = getattr(result, "timings", None)
    wall_ms = float(getattr(timings, "orchestration_wall_ms", 0.0) or 0.0)
    tool_exec_ms = float(getattr(timings, "tool_exec_ms", 0.0) or 0.0)
    llm_ms = float(getattr(timings, "llm_total_ms", 0.0) or 0.0)
    if wall_ms <= 0.0:
        wall_ms = (time.perf_counter() - turn_started) * 1000.0
    if llm_ms <= 0.0:
        llm_ms = _llm_ms_since(budget, log_start)
    spoken = result.text if result else ""
    trace = getattr(result, "trace_record", None) if result else None
    turn: dict[str, Any] = {
        "scenario_id": scenario["id"],
        "kind": scenario["kind"],
        "spoken_text": spoken,
        "fallback_reason": getattr(result, "fallback_reason", None),
        "llm_bypass": False,
        "stages_ms": {
            "tool_orchestrator_wall_ms": wall_ms,
            "tool_exec_ms": tool_exec_ms,
            "llm_ms": llm_ms,
        },
        "e2e_ms": wall_ms,
    }
    if spoken and live:
        turn["tts"] = synthesize_spoken_line(
            spoken,
            budget=budget,
            gateways=gateways,
            live=live,
            orchestration_ms=wall_ms,
        )
        tts_ms = (turn["tts"].get("stages_ms") or {}).get("tts_ms")
        if tts_ms is not None:
            turn["stages_ms"]["tts_ms"] = float(tts_ms)
            turn["e2e_ms"] = wall_ms + float(tts_ms)
        first_audio = turn["tts"].get("e2e_first_audio_ms")
        if first_audio is not None:
            turn["stages_ms"]["e2e_first_audio_ms"] = float(first_audio)
            turn["e2e_first_audio_ms"] = float(first_audio)
        first_tts = (turn["tts"].get("stages_ms") or {}).get("tts_first_byte_ms")
        if first_tts is not None:
            turn["stages_ms"]["tts_first_byte_ms"] = float(first_tts)
        if trace and isinstance(trace, dict) and turn.get("tts"):
            enrich_trace_tts(
                trace,
                tts_ms=tts_ms,
                tts_chars=int(turn["tts"].get("tts_chars") or len(spoken)),
                tts_est_cost_usd=float(turn["tts"].get("est_cost_usd") or 0.0),
            )
    if write_trace and trace and isinstance(trace, dict):
        append_trace_record(trace)
    return turn


def _run_critical_rules(
    scenario: Scenario,
    *,
    budget: LiveEvalBudget,
    gateways: LiveEvalGateways,
    live: bool,
) -> dict[str, Any]:
    from telemetry.engineer_v2.policy import decide

    prev = race_facts_for_frame(int(scenario.get("prev_frame_index", 2)))
    cur = race_facts_for_frame(int(scenario.get("frame_index", 3)))
    started = time.perf_counter()
    rows = decide(prev, cur, Dialogue(), ptt_down=False)
    critical = [row for row in rows if int(getattr(row, "priority", 0)) >= PRIORITY_CRITICAL]
    text = critical[0].text if critical else ""
    policy_ms = (time.perf_counter() - started) * 1000.0
    turn: dict[str, Any] = {
        "scenario_id": scenario["id"],
        "kind": scenario["kind"],
        "spoken_text": text,
        "critical_rules_only": bool(text),
        "llm_bypass": bool(text),
        "stages_ms": {"policy_ms": policy_ms},
        "e2e_ms": policy_ms,
    }
    if text and live:
        turn["tts"] = synthesize_spoken_line(text, budget=budget, gateways=gateways, live=live)
        tts_ms = (turn["tts"].get("stages_ms") or {}).get("tts_ms")
        if tts_ms is not None:
            turn["stages_ms"]["tts_ms"] = float(tts_ms)
            turn["e2e_ms"] = policy_ms + float(tts_ms)
    return turn


def _run_proactive_p6(
    scenario: Scenario,
    *,
    budget: LiveEvalBudget,
    gateways: LiveEvalGateways,
    live: bool,
    write_trace: bool,
) -> dict[str, Any]:
    from telemetry.engineer_v2.llm_openai import OpenAiLlmConfig, OpenAiLlmProvider
    from telemetry.engineer_v2.p6_tick import run_p6_tick

    started = time.perf_counter()
    log_start = len(budget.call_log)
    facts = proactive_picker_facts()
    llm = OpenAiLlmProvider(OpenAiLlmConfig(timeout_s=live_llm_cap_s()))
    try:
        result = run_p6_tick(
            None,
            facts,
            Dialogue(),
            tool_rows=proactive_picker_tool_rows(),
            shadow=True,
            model=proactive_eval_model(laps_to_cliff=2),
            llm=llm,
        )
    except RuntimeError as exc:
        if str(exc).startswith("live_eval_cap:"):
            return {"scenario_id": scenario["id"], "kind": scenario["kind"], "aborted": budget.aborted_reason}
        raise
    tick_ms = (time.perf_counter() - started) * 1000.0
    llm_ms = _llm_ms_since(budget, log_start)
    spoken = result.spoken_text if result else ""
    trace = result.trace_record if result is not None else None
    turn: dict[str, Any] = {
        "scenario_id": scenario["id"],
        "kind": scenario["kind"],
        "spoken_text": spoken,
        "detectors_seen": [c.detector_id for c in (result.candidates if result else [])],
        "llm_bypass": False,
        "stages_ms": {"p6_tick_ms": tick_ms, "llm_ms": llm_ms},
        "e2e_ms": tick_ms,
    }
    if spoken and live:
        turn["tts"] = synthesize_spoken_line(spoken, budget=budget, gateways=gateways, live=live)
        tts_ms = (turn["tts"].get("stages_ms") or {}).get("tts_ms")
        if tts_ms is not None:
            turn["stages_ms"]["tts_ms"] = float(tts_ms)
            turn["e2e_ms"] = tick_ms + float(tts_ms)
        if trace and isinstance(trace, dict) and turn.get("tts"):
            enrich_trace_tts(
                trace,
                tts_ms=tts_ms,
                tts_chars=int(turn["tts"].get("tts_chars") or len(spoken)),
                tts_est_cost_usd=float(turn["tts"].get("est_cost_usd") or 0.0),
            )
    if write_trace and trace and isinstance(trace, dict):
        append_trace_record(trace)
    return turn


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

    os.environ["F1_PG_ENABLED"] = "0"
    os.environ["F1_RADIO_PLANNER"] = "rules"
    os.environ["F1_HTTP_REUSE"] = "1"
    os.environ["F1_ENGINEER_V2_TOOLS"] = "1"
    os.environ["F1_ENGINEER_V2_LLM"] = "openai"
    os.environ["F1_ENGINEER_V2_P6_SHADOW"] = "1"
    os.environ["F1_ENGINEER_V2_P6_LLM"] = "1"

    budget = LiveEvalBudget(caps=caps)
    gateways = gateways or LiveEvalGateways()
    http = _BudgetedHttp(budget=budget, gateways=gateways)
    scenario_list = list(scenarios or default_live_eval_scenarios())[: caps.max_turns]
    turns: list[dict[str, Any]] = []

    http.install()
    try:
        for scenario in scenario_list:
            if budget.aborted_reason:
                break
            if time.perf_counter() - wall_started > caps.max_wall_s:
                budget.abort("max_wall_s")
                break
            kind = str(scenario.get("kind") or "")
            if kind == "driver_tools":
                turn = _run_driver_tools(
                    scenario,
                    budget=budget,
                    gateways=gateways,
                    live=True,
                    write_trace=True,
                )
            elif kind == "critical_rules":
                turn = _run_critical_rules(scenario, budget=budget, gateways=gateways, live=True)
            elif kind == "proactive_p6":
                turn = _run_proactive_p6(
                    scenario,
                    budget=budget,
                    gateways=gateways,
                    live=True,
                    write_trace=True,
                )
            else:
                turn = {"scenario_id": scenario.get("id"), "skipped": f"unknown_kind:{kind}"}
            turns.append(turn)
    finally:
        http.restore()

    bypass = [
        t["scenario_id"]
        for t in turns
        if t.get("critical_rules_only") and str(t.get("spoken_text") or "").strip()
    ]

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
        "latency": summarize_stage_latencies(turns),
        "critical_llm_bypass_turns": bypass,
        "price_table_note": P6_LIVE_PRICE_TABLE_DOC,
    }


__all__ = [
    "LiveEvalGateways",
    "default_live_eval_scenarios",
    "latency_percentiles",
    "load_p6_live_eval_env",
    "run_p6_live_eval",
    "summarize_stage_latencies",
    "synthesize_spoken_line",
]