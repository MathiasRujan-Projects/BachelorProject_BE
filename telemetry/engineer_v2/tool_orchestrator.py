"""Tool-calling orchestrator for P6-3 (F1_ENGINEER_V2_TOOLS=1).

Read-only tools only. Falls back to :func:`conversation._render` on timeout,
grounding failure, or controller errors. Never writes ``brief.action``.
"""
from __future__ import annotations

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence

from telemetry.engineer_v2.multipart_compose import compose_multipart_answer, uncovered_slots
from telemetry.engineer_v2.request_slots import answer_language, extract_request_slots
from telemetry.engineer_v2.tool_prefetch import prefetch_tool_names

from telemetry.engineer_v2.conversation import (
    ConversationLayer,
    _allowed_map,
    _render,
    guard_phase5_text,
)
from telemetry.engineer_v2.contract import Dialogue, RaceFacts, Utterance
from telemetry.engineer_v2.llm import (
    UNKNOWN,
    _claims_supported,
    phrasing_grounded,
)
from telemetry.engineer_v2.speech_numbers import spoken_numeric_values, spoken_values_grounded
from telemetry.engineer_v2.tools_registry import (
    ALL_TOOL_NAMES,
    ToolSession,
    invoke_tool,
    tool_report_for_trace,
    tools_v2_enabled,
)
from telemetry.engineer_v2.trace import append_trace_record, new_trace_id, utc_now_iso

MAX_MODEL_ROUNDS = 2
_TOOL_SPEAK_MAX_TOKENS_ENV = "F1_ENGINEER_V2_TOOL_MAX_TOKENS"
_REGEN_BUDGET_ENV = "F1_ORCHESTRATOR_REGEN_BUDGET_S"


def orchestrator_regen_budget_s() -> float:
    raw = (os.getenv(_REGEN_BUDGET_ENV) or "").strip()
    if raw:
        try:
            return max(0.3, min(3.0, float(raw)))
        except (TypeError, ValueError):
            pass
    return 1.25


def tool_speak_max_tokens() -> int:
    raw = (os.getenv(_TOOL_SPEAK_MAX_TOKENS_ENV) or "").strip()
    if raw:
        try:
            return max(32, min(256, int(raw)))
        except (TypeError, ValueError):
            pass
    return 120


def _compact_tool_descriptions() -> bool:
    return (os.getenv("F1_ENGINEER_V2_TOOL_SCHEMA_COMPACT") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def _enrich_tool_rows_for_grounding(tool_rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Add derived second-scale, lap-clock, and spoken phrase fields for grounding."""
    from telemetry.engineer_v2.grounding_enrich import enrich_tool_row_for_grounding

    return [enrich_tool_row_for_grounding(row) for row in tool_rows]


def _flatten_tool_payloads(tool_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"tools": []}
    for row in tool_rows:
        chunk: dict[str, Any] = {"name": row.get("name")}
        basis = row.get("basis")
        result = row.get("result")
        if isinstance(basis, dict):
            chunk["basis"] = basis
        if isinstance(result, dict):
            chunk["result"] = result
        out["tools"].append(chunk)
        for part in (basis, result):
            if isinstance(part, dict):
                for key, value in part.items():
                    out[str(key)] = value
    return out


def _counterfactual_row_requires_numbers(tool_rows: Sequence[Mapping[str, Any]]) -> bool:
    for row in tool_rows:
        if str(row.get("name") or "") != "evaluate_stop_counterfactual" or not row.get("available"):
            continue
        block = row.get("result")
        if not isinstance(block, dict):
            continue
        if isinstance(block.get("delta_s"), (int, float)):
            return True
    return False


def _scoped_grounding_payload(
    tool_rows: Sequence[Mapping[str, Any]],
    *,
    question: str = "",
    intent: str = "",
) -> dict[str, Any]:
    """Prefer the tool row that matches the asked car/metric (gap leader vs ahead, named rival)."""
    enriched = _enrich_tool_rows_for_grounding(tool_rows)
    folded = " ".join(str(question or "").lower().split())
    intent_u = str(intent or "").upper()
    gap_row = None
    for row in enriched:
        if str(row.get("name") or "") != "get_gap":
            continue
        res = row.get("result") if isinstance(row.get("result"), dict) else {}
        to = str(res.get("to") or "")
        if intent_u == "GAP_LEADER" or re.search(r"\b(leader|in testa|from the lead)\b", folded):
            if to == "leader":
                gap_row = row
                break
        elif intent_u == "GAP_TARGET" or re.search(
            r"\b(hamilton|verstappen|leclerc|albon|p\s*\d{1,2}|position\s+\d{1,2})\b", folded
        ):
            if to not in ("ahead", "behind", "leader", ""):
                gap_row = row
                break
        elif intent_u in ("GAP_BEHIND", "CAR_BEHIND") or re.search(r"\b(behind|dietro)\b", folded):
            if to == "behind":
                gap_row = row
                break
        elif intent_u in ("GAP_AHEAD", "CAR_AHEAD", "LAP_TIME_AHEAD") or re.search(
            r"\b(ahead|in front|davanti)\b", folded
        ):
            if to == "ahead":
                gap_row = row
                break
    if gap_row is not None:
        merged = _flatten_tool_payloads([gap_row])
        merged["grounding_scope"] = "get_gap"
        return merged
    return _flatten_tool_payloads(tool_rows)


def tool_results_grounded(
    spoken: str,
    tool_rows: Sequence[Mapping[str, Any]],
    *,
    facts: Optional[Mapping[str, Any]] = None,
    question: str = "",
    intent: str = "",
) -> bool:
    """Every spoken number must appear in a tool basis/result for this turn."""
    text = " ".join(str(spoken or "").split())
    if not text:
        return False
    if _counterfactual_row_requires_numbers(tool_rows) and not spoken_numeric_values(text):
        return False
    allowed = _scoped_grounding_payload(tool_rows, question=question, intent=intent)
    try:
        corpus = json.dumps(allowed, default=str, ensure_ascii=True).lower()
    except (TypeError, ValueError):
        corpus = str(allowed).lower()
    facts_map = dict(facts or {})
    facts_map.update(allowed)
    if not spoken_values_grounded(text, allowed):
        return False
    if not _driver_quoted_numbers_grounded(text, question, allowed):
        return False
    if not _claims_supported(text, corpus):
        return False
    return True


def _driver_quoted_numbers_grounded(spoken: str, question: str, allowed: Mapping[str, Any]) -> bool:
    """Explicit digit quotes in the question must match tool output if repeated in the reply."""
    from decimal import ROUND_HALF_UP, Decimal

    from telemetry.engineer_v2.llm import _NUMBER, _has_measured_number, _numbers_equal
    from telemetry.engineer_v2.speech_numbers import _ms_seconds_equivalent

    q = " ".join(str(question or "").split())
    if not q:
        return True
    digit_tokens = [t for t in _NUMBER.findall(q) if t]
    if not digit_tokens:
        return True
    spoken_nums = spoken_numeric_values(spoken)

    def matches_tool(val: float) -> bool:
        if _has_measured_number(allowed, val):
            return True
        if _ms_seconds_equivalent(allowed, val):
            return True
        tenths = float(Decimal(str(val)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
        if _has_measured_number(allowed, tenths):
            return True
        return False

    for token in digit_tokens:
        try:
            quoted = float(token)
        except ValueError:
            continue
        echoed = any(
            _numbers_equal(quoted, val) or round(quoted, 1) == round(val, 1) for val in spoken_nums
        )
        if not echoed:
            continue
        if not matches_tool(quoted) and not matches_tool(round(quoted, 1)):
            return False
    return True


def tool_openai_definitions(*, compact: Optional[bool] = None) -> list[dict[str, Any]]:
    """Model-facing tool list: any combination allowed."""
    slim = _compact_tool_descriptions() if compact is None else bool(compact)
    defs: list[dict[str, Any]] = []
    for name in sorted(ALL_TOOL_NAMES):
        parameters: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}
        if name == "evaluate_stop_counterfactual":
            parameters = {
                "type": "object",
                "properties": {
                    "lap": {"type": "integer"},
                    "compound": {"type": "string"},
                    "two_stop": {"type": "boolean"},
                },
                "required": ["lap"],
                "additionalProperties": False,
            }
        elif name == "plan_for_pit":
            parameters = {
                "type": "object",
                "properties": {
                    "pit_lap": {
                        "type": "integer",
                        "description": "Lap number when the car would pit (future lap).",
                    },
                    "compound": {
                        "type": "string",
                        "description": (
                            "Optional tyre: C3/C4/C5/C6, soft/medium/hard/intermediate/wet, "
                            "or numeric compound code."
                        ),
                    },
                },
                "required": ["pit_lap"],
                "additionalProperties": False,
            }
        elif name == "compute_derived_metrics":
            parameters = {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": [
                            "gap_trend_per_lap",
                            "laps_to_catch",
                            "lap_time_delta",
                            "stint_laps_remaining",
                            "race_laps_remaining",
                        ],
                    },
                    "side": {"type": "string", "enum": ["ahead", "behind"]},
                    "gap_s": {"type": "number"},
                    "gap_trend_per_lap_s": {"type": "number"},
                    "pace_delta_ms": {"type": "number"},
                },
                "required": ["operation"],
                "additionalProperties": False,
            }
        elif name == "set_damage_ack":
            parameters = {
                "type": "object",
                "properties": {
                    "ack": {
                        "type": "boolean",
                        "description": "True to acknowledge wing/body damage and suppress repeat damage nag.",
                    },
                },
                "additionalProperties": False,
            }
        elif name in ("weather_speech_bundle", "v1_bridge_answer"):
            parameters = {
                "type": "object",
                "properties": {"question": {"type": "string"}, "timeout_s": {"type": "number"}},
                "additionalProperties": False,
            }
        else:
            from telemetry.engineer_v2.race_tool_schemas import RACE_TOOL_PARAMETERS

            if name in RACE_TOOL_PARAMETERS:
                parameters = RACE_TOOL_PARAMETERS[name]
        if slim:
            desc = f"Read-only `{name}`."
        else:
            desc = (
                f"Read-only race engineer tool `{name}`. "
                "Combine freely with other tools; results are advisory only."
            )
        defs.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": desc,
                    "parameters": parameters,
                },
            }
        )
    return defs


@dataclass
class ToolRound:
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    content: str = ""
    usage: Optional[dict[str, Any]] = None


class ToolController(Protocol):
    def classify_intent(self, question: str, dialogue: Any) -> str: ...

    def complete_round(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        timeout_s: float,
    ) -> ToolRound: ...


@dataclass
class EmptyToolController:
    """Immediate fallback when tools are on but no model controller is configured."""

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        from telemetry.engineer_v2.llm import FakeLlm

        return FakeLlm().classify_intent(question, dialogue)

    def complete_round(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        timeout_s: float,
    ) -> ToolRound:
        del messages, tools, timeout_s
        return ToolRound()


class OpenAiToolController:
    """Chat Completions tool rounds using the existing OpenAI provider key/config."""

    def __init__(self, provider: Any) -> None:
        self._provider = provider
        self._dialogue: Any = None

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        self._dialogue = dialogue
        return self._provider.classify_intent(question, dialogue)

    def complete_round(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        timeout_s: float,
    ) -> ToolRound:
        from telemetry.engineer_v2.llm_openai import OpenAiLlmMissingKeyError, _post_json, api_key

        key = api_key()
        if not key:
            raise OpenAiLlmMissingKeyError("OPENAI_API_KEY is not set")
        model = self._provider._config.resolved_model()
        body = {
            "model": model,
            "temperature": self._provider._config.temperature,
            "max_tokens": tool_speak_max_tokens(),
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "parallel_tool_calls": True,
        }
        payload, llm_ms = _post_json(body, key, max(0.1, float(timeout_s)))
        usage_block = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        from telemetry.engineer_v2.llm_openai import estimate_cost

        usage = {
            "model": model,
            "prompt_tokens": int(usage_block.get("prompt_tokens") or 0),
            "completion_tokens": int(usage_block.get("completion_tokens") or 0),
            "est_cost_usd": estimate_cost(
                int(usage_block.get("prompt_tokens") or 0),
                int(usage_block.get("completion_tokens") or 0),
                model,
            ),
            "latency_ms": round(float(llm_ms), 3),
        }
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            return ToolRound()
        message = choices[0].get("message") if isinstance(choices[0], dict) else {}
        if not isinstance(message, dict):
            return ToolRound()
        content = str(message.get("content") or "").strip()
        raw_calls = message.get("tool_calls")
        parsed: list[dict[str, Any]] = []
        if isinstance(raw_calls, list):
            for item in raw_calls:
                if not isinstance(item, dict):
                    continue
                fn = item.get("function") if isinstance(item.get("function"), dict) else {}
                parsed.append(
                    {
                        "id": item.get("id"),
                        "name": fn.get("name"),
                        "arguments": fn.get("arguments") or {},
                    }
                )
        return ToolRound(tool_calls=parsed, content=content, usage=usage)


@dataclass
class ToolScriptLlm:
    """Scripted model rounds for tests (parallel tool_calls supported)."""

    rounds: list[ToolRound]
    _index: int = 0

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        del question, dialogue
        return UNKNOWN

    def complete_round(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        timeout_s: float,
    ) -> ToolRound:
        del messages, tools
        deadline = time.perf_counter() + max(0.0, float(timeout_s))
        if self._index >= len(self.rounds):
            if time.perf_counter() > deadline:
                return ToolRound()
            return ToolRound(content="")
        row = self.rounds[self._index]
        self._index += 1
        if time.perf_counter() > deadline:
            return ToolRound()
        return row


@dataclass
class OrchestratorTimings:
    """Disjoint stage timings (ms); wall clock is not duplicated in llm/tool sums."""

    tool_exec_ms: float = 0.0
    llm_round_ms: tuple[float, ...] = ()
    orchestration_wall_ms: float = 0.0

    @property
    def llm_total_ms(self) -> float:
        return sum(self.llm_round_ms)

    def latencies_payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "orchestration_ms": round(self.orchestration_wall_ms, 3),
            "tool_exec_ms": round(self.tool_exec_ms, 3),
            "llm_total_ms": round(self.llm_total_ms, 3),
        }
        for index, ms in enumerate(self.llm_round_ms):
            out[f"llm_round_{index + 1}_ms"] = round(ms, 3)
        return out


@dataclass
class OrchestratorTurnResult:
    text: str
    tool_rows: list[dict[str, Any]]
    llm_calls: list[dict[str, Any]]
    fallback_reason: Optional[str]
    intent: str
    orchestration_ms: float
    timings: OrchestratorTimings = field(default_factory=OrchestratorTimings)
    trace_record: Optional[dict[str, Any]] = None
    suppressed: bool = False


def _phase5_stability_token(facts: RaceFacts) -> str:
    """Phase 5 call identity only (no live lap or telemetry numbers)."""
    compound = ""
    tyre = facts.tyre_compound
    if tyre is not None and getattr(tyre, "fresh", False):
        compound = str(tyre.value)
    return "|".join(
        [
            str(bool(getattr(facts, "decision_fresh", False))),
            str(getattr(facts, "action", "") or ""),
            str(facts.radio_action or ""),
            str(getattr(facts, "target_lap", "")),
            str(getattr(facts, "reason", "") or ""),
            str(getattr(facts, "box_source", "") or ""),
            compound,
        ]
    )


def _turn_stability_token(facts: RaceFacts) -> str:
    """Fingerprint race-critical fields; if this changes mid-turn, drop conversational speech.

    Does not include ``live_lap`` or other ticking numbers — grounding covers those.
    Suppresses when Phase 5 action/compound/window call, SC/VSC/red, damage, or penalties change.

    Safety car state uses ``RaceFacts.safety_car`` string codes: ``none``, ``sc``, ``vsc``,
    ``formation``, and ``red`` for red flag (same field as SC/VSC in live UDP).
    ``radio_action`` captures the brief's race-control remap when present.
    """
    sc = None
    if facts.safety_car is not None and facts.safety_car.fresh:
        sc = facts.safety_car.value
    sc_phase = ""
    if isinstance(sc, str):
        low = sc.strip().lower()
        if low in ("sc", "vsc", "red", "formation", "none"):
            sc_phase = low
    damage_key = ""
    if facts.damage is not None and facts.damage.fresh and isinstance(facts.damage.value, dict):
        try:
            damage_key = json.dumps(facts.damage.value, sort_keys=True, default=str)
        except (TypeError, ValueError):
            damage_key = str(facts.damage.value)
    pen = None
    if facts.penalties is not None and facts.penalties.fresh:
        pen = facts.penalties.value
    return "|".join(
        [
            _phase5_stability_token(facts),
            str(sc),
            sc_phase,
            damage_key,
            str(pen),
        ]
    )


def _polish_final_reply(
    question: str,
    spoken: str,
    facts: RaceFacts,
    *,
    strategy: Optional[Mapping[str, Any]] = None,
) -> str:
    from telemetry.engineer_v2.orchestrator_radio_finalize import finalize_radio_reply
    from telemetry.engineer_v2.tool_fallback import polish_driver_speech

    polished = polish_driver_speech(spoken, facts, strategy=dict(strategy) if isinstance(strategy, Mapping) else None)
    return finalize_radio_reply(question, polished, facts=facts)


def _live_lap_int(facts: RaceFacts) -> Optional[int]:
    live = getattr(facts, "live_lap", None)
    if live is None or getattr(live, "value", None) is None:
        return None
    try:
        return int(live.value)
    except (TypeError, ValueError):
        return None


def _lap_rival_ref_from_answer(
    intent: str, question: str, fast: Any
) -> Optional[Any]:
    from telemetry.engineer_v2.contract import LapRivalRef

    if intent not in ("RIVAL_LAP_DELTA", "OPPONENT_LAP"):
        return None
    details = getattr(fast, "details", None) or {}
    if intent == "OPPONENT_LAP":
        vidx = details.get("vehicle_idx")
        race_no = None
        match = re.search(
            r"\bcar\s+(?:number\s*)?(\d{1,2})|number\s+(\d{1,2})|macchina\s+(\d{1,2})",
            str(question or ""),
            re.I,
        )
        if match:
            race_no = int(next(g for g in match.groups() if g))
        return LapRivalRef(
            vehicle_idx=int(vidx) if vidx is not None else None,
            race_number=race_no,
            name=details.get("name"),
        )
    rival = details.get("rival") if isinstance(details.get("rival"), dict) else None
    if rival is None and isinstance(details, dict):
        block = details.get("result")
        if isinstance(block, dict):
            rival = block.get("rival")
    if isinstance(rival, dict):
        vidx = rival.get("vehicle_idx", rival.get("index"))
        return LapRivalRef(
            vehicle_idx=int(vidx) if vidx is not None else None,
            race_number=rival.get("race_number"),
            name=rival.get("name"),
        )
    match = re.search(
        r"\bcar\s+(?:number\s*)?(\d{1,2})|number\s+(\d{1,2})|macchina\s+(\d{1,2})",
        str(question or ""),
        re.I,
    )
    if match:
        return LapRivalRef(race_number=int(next(g for g in match.groups() if g)))
    return None


def _note_dialogue_turn(
    dialogue: Dialogue,
    question: str,
    spoken: str,
    topic: str,
    *,
    lap: Optional[int],
) -> None:
    from telemetry.engineer_v2.contract import REFERENT_CAR_AHEAD, REFERENT_CAR_BEHIND, REFERENTS
    from telemetry.engineer_v2.memory import resolve_reference

    folded = str(question or "").lower()
    if "behind" in folded and "ahead" not in folded:
        referent = REFERENT_CAR_BEHIND
    elif any(token in folded for token in ("ahead", "in front")):
        referent = REFERENT_CAR_AHEAD
    else:
        referent = resolve_reference(question, dialogue).referent
    if not spoken.strip():
        dialogue.note_question(question, referent)
        return
    dialogue.note_spoken(topic or "conversation", text=spoken, lap_at_turn=lap)
    dialogue.note_question(question, referent)


def _validate_spoken_line(
    spoken: str,
    *,
    ground_rows: list[dict[str, Any]],
    facts_map: dict[str, Any],
    facts: RaceFacts,
    tool_rows: list[dict[str, Any]],
    question: str = "",
    intent: str = "",
) -> tuple[str, Optional[str]]:
    """Return (accepted_text, violation_reason)."""
    from telemetry.engineer_v2.orchestrator_guards import apply_orchestrator_guards

    if not spoken.strip():
        return "", "empty"
    if not tool_results_grounded(
        spoken, ground_rows, facts=facts_map, question=question, intent=intent
    ):
        return "", "grounding"
    from telemetry.engineer_v2.tool_fallback import scrub_engineer_internals

    scoped = apply_orchestrator_guards(scrub_engineer_internals(spoken), facts, tool_rows=tool_rows)
    if not scoped.strip():
        return "", "phase5_text"
    if scoped.startswith("The call isn't current"):
        return "", "phase5_text"
    return scoped, None


def _regenerate_spoken(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    violation: str,
    controller: ToolController,
    deadline: float,
    llm_calls: list[dict[str, Any]],
    llm_rounds: list[float],
) -> str:
    regen_budget = orchestrator_regen_budget_s()
    if time.perf_counter() + regen_budget > deadline:
        return ""
    messages.append(
        {
            "role": "user",
            "content": json.dumps(
                {
                    "regeneration": True,
                    "violation": violation,
                    "instruction": "Rewrite one grounded English radio sentence fixing the violation.",
                },
                ensure_ascii=True,
            ),
        }
    )
    round_started = time.perf_counter()
    try:
        model_round = controller.complete_round(
            messages, tools, timeout_s=min(regen_budget, deadline - time.perf_counter())
        )
    except Exception:
        return ""
    llm_round_ms = (time.perf_counter() - round_started) * 1000.0
    llm_rounds.append(llm_round_ms)
    if model_round.usage:
        llm_calls.append({**model_round.usage, "role": "regen"})
    return " ".join(str(model_round.content or "").split())


def _facts_mapping(facts: Any) -> dict[str, Any]:
    if hasattr(facts, "public") and callable(facts.public):
        return dict(facts.public())
    if isinstance(facts, Mapping):
        return dict(facts)
    out: dict[str, Any] = {}
    for key in ("action", "session_uid", "position", "decision_fresh", "live_lap"):
        if hasattr(facts, key):
            out[key] = getattr(facts, key)
    return out


def _minimal_trace(
    *,
    question: str,
    intent: str,
    spoken: str,
    tool_rows: list[dict[str, Any]],
    llm_calls: list[dict[str, Any]],
    facts: Any,
    fallback_reason: Optional[str],
    orchestration_ms: float,
    timings: Optional[OrchestratorTimings] = None,
    rejected_draft: Optional[str] = None,
) -> dict[str, Any]:
    facts_map = _facts_mapping(facts)
    lap_value = facts_map.get("live_lap")
    if lap_value is not None and not isinstance(lap_value, bool):
        try:
            lap_value = int(lap_value)
        except (TypeError, ValueError):
            lap_value = None
    return {
        "trace_id": new_trace_id(),
        "timestamp_utc": utc_now_iso(),
        "session_uid": str(facts_map.get("session_uid") or "") or None,
        "lap": lap_value,
        "kind": "driver_turn",
        "trigger": {
            "driver_text": question,
            "intent": intent,
            "detector_id": None,
            "source": "voice",
        },
        "telemetry_inputs": [],
        "tools_called": tool_rows,
        "models_used": [],
        "predicted_outcomes": [],
        "phase5_action": {
            "action": facts_map.get("action"),
            "decision_fresh": bool(facts_map.get("decision_fresh")),
            "target_lap": facts_map.get("target_lap"),
        },
        "evidence": [f"tool:{row.get('name')}" for row in tool_rows],
        "spoken_text": spoken,
        "guards": {
            "phase5_text": "allowed",
            "phase5_quote": "n/a",
            "grounding": "passed" if not fallback_reason else "rejected",
            "reason": fallback_reason,
            "rejected_draft": rejected_draft,
        },
        "llm_calls": llm_calls,
        "candidates": [],
        "fallback_reason": fallback_reason,
        "latencies": {
            "stt_ms": None,
            "ack_ms": None,
            "tts_ms": None,
            "speech_end_to_audio_ms": None,
            **((timings or OrchestratorTimings(orchestration_wall_ms=orchestration_ms)).latencies_payload()),
        },
    }


def _parse_tool_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return dict(raw_args)
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _invoke_one_tool(
    call: Mapping[str, Any],
    *,
    session: ToolSession,
    deadline: float,
    tool_rows: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], float]:
    call_id = str(call.get("id") or f"call_{len(tool_rows)}")
    name = str(call.get("name") or "")
    args = _parse_tool_args(call.get("arguments"))
    remaining_tool = max(0.0, deadline - time.perf_counter())
    session.bridge_timeout_s = remaining_tool
    if name == "v1_bridge_answer" and args.get("timeout_s") is not None:
        try:
            args = dict(args)
            args["timeout_s"] = min(float(args["timeout_s"]), remaining_tool)
        except (TypeError, ValueError):
            pass
    started = time.perf_counter()
    report, _latency = invoke_tool(name, session, args)
    latency_ms = (time.perf_counter() - started) * 1000.0
    row = tool_report_for_trace(report, args=args, latency_ms=latency_ms)
    assistant_call = {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=True)},
    }
    tool_message = {
        "role": "tool",
        "tool_call_id": call_id,
        "content": json.dumps(report.public(), ensure_ascii=True),
    }
    return row, {"assistant": assistant_call, "tool": tool_message}, latency_ms


def _execute_tool_calls_parallel(
    calls: Sequence[Mapping[str, Any]],
    *,
    session: ToolSession,
    deadline: float,
    tool_rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float]:
    if not calls:
        return [], [], 0.0
    if len(calls) == 1:
        row, parts, latency_ms = _invoke_one_tool(calls[0], session=session, deadline=deadline, tool_rows=tool_rows)
        tool_rows.append(row)
        return [parts["assistant"]], [parts["tool"]], latency_ms
    batch_started = time.perf_counter()
    rows_local: list[dict[str, Any]] = []
    assistant: list[dict[str, Any]] = []
    tool_messages: list[dict[str, Any]] = []
    order: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}

    def work(call: Mapping[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
        row, parts, _ = _invoke_one_tool(call, session=session, deadline=deadline, tool_rows=rows_local)
        call_id = str(parts["assistant"].get("id") or "")
        return call_id, row, parts

    with ThreadPoolExecutor(max_workers=min(8, len(calls))) as pool:
        futures = [pool.submit(work, call) for call in calls]
        for future in as_completed(futures):
            if time.perf_counter() >= deadline:
                break
            call_id, row, parts = future.result()
            order[call_id] = (row, parts)
    for call in calls:
        call_id = str(call.get("id") or "")
        if call_id not in order:
            continue
        row, parts = order[call_id]
        tool_rows.append(row)
        assistant.append(parts["assistant"])
        tool_messages.append(parts["tool"])
    wall_ms = (time.perf_counter() - batch_started) * 1000.0
    return assistant, tool_messages, wall_ms


def _inject_prefetch(
    messages: list[dict[str, Any]],
    *,
    names: Sequence[str],
    session: ToolSession,
    deadline: float,
    tool_rows: list[dict[str, Any]],
) -> float:
    if not names:
        return 0.0
    from telemetry.engineer_v2.race_prefetch import prefetch_args_for_tool

    synthetic_calls = []
    for index, name in enumerate(names):
        args = prefetch_args_for_tool(name, session.question or "") or {}
        synthetic_calls.append({"id": f"prefetch_{index}", "name": name, "arguments": args})
    assistant, tool_messages, wall_ms = _execute_tool_calls_parallel(
        synthetic_calls, session=session, deadline=deadline, tool_rows=tool_rows
    )
    if not assistant:
        return 0.0
    messages.append({"role": "assistant", "tool_calls": assistant, "content": ""})
    messages.extend(tool_messages)
    return wall_ms


def _fallback_utterance(
    question: str,
    facts: RaceFacts,
    dialogue: Dialogue,
    snapshot: Mapping[str, Any],
    intent: str,
    reason: str,
) -> str:
    layer = ConversationLayer()
    draft = _render(intent, question, facts, dialogue, snapshot)
    allowed = _allowed_map(facts, draft.facts_used)
    try:
        spoken = layer._llm.phrase(draft.text, allowed)
    except Exception:
        spoken = draft.text
    if not isinstance(spoken, str) or not phrasing_grounded(spoken, draft.text, allowed):
        spoken = draft.text
    guarded = guard_phase5_text(" ".join(str(spoken).split()), facts)
    return guarded or draft.text


def run_tool_turn(
    question: str,
    facts: RaceFacts,
    snapshot: Mapping[str, Any],
    *,
    brief: Mapping[str, Any],
    shadow: Optional[Mapping[str, Any]] = None,
    dialogue: Optional[Dialogue] = None,
    deadline_s: float,
    controller: ToolController,
    write_trace: bool = True,
) -> OrchestratorTurnResult:
    """At most two model rounds; each round may request parallel tool calls."""
    started = time.perf_counter()
    dialogue = dialogue or Dialogue()
    import os

    dialogue.refresh_lap_rival_context(_live_lap_int(facts))
    from telemetry.voice_talkback.context import build_context
    from telemetry.voice_talkback.conversation_gate import evaluate_transcript_gate
    from telemetry.voice_talkback.fast_path import try_rules_fast_answer

    ctx = build_context(snapshot, brief, shadow)
    from telemetry.engineer_v2.follow_up_expand import expand_follow_up_question

    question = expand_follow_up_question(question, dialogue)
    rules_fast_on = (os.getenv("F1_ENGINEER_V2_RULES_FAST") or "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    gate_line = evaluate_transcript_gate(
        question,
        session_uid=getattr(facts, "session_uid", None),
        live_lap=getattr(ctx, "live_lap", None),
    )
    if gate_line is not None:
        orchestration_ms = (time.perf_counter() - started) * 1000.0
        silent = not str(gate_line).strip()
        trace = _minimal_trace(
            question=question,
            intent="TRANSCRIPT_GATE",
            spoken=gate_line if not silent else "",
            tool_rows=[],
            llm_calls=[],
            facts=facts,
            fallback_reason=None,
            orchestration_ms=orchestration_ms,
            timings=OrchestratorTimings(),
        )
        if write_trace:
            try:
                append_trace_record(trace)
            except (OSError, ValueError):
                pass
        return OrchestratorTurnResult(
            text="" if silent else gate_line,
            tool_rows=[],
            llm_calls=[],
            fallback_reason="silent_gate" if silent else None,
            intent="TRANSCRIPT_GATE",
            orchestration_ms=orchestration_ms,
            timings=OrchestratorTimings(),
            trace_record=trace,
        )
    multipart_slots = extract_request_slots(question)
    allow_rules_fast = rules_fast_on and isinstance(controller, (EmptyToolController, OpenAiToolController))
    if len(multipart_slots) > 1:
        allow_rules_fast = False
    fast = (
        try_rules_fast_answer(question, ctx, facts=facts, dialogue=dialogue)
        if allow_rules_fast
        else None
    )
    fast_fallback: Optional[str] = None
    if fast is not None and fast.details.get("phase5_guard"):
        fast_fallback = str(fast.details["phase5_guard"])
    if fast is not None and fast.text:
        from telemetry.engineer_v2.tool_fallback import polish_driver_speech

        fast.text = polish_driver_speech(fast.text, facts)
        orchestration_ms = (time.perf_counter() - started) * 1000.0
        intent = fast.intent or "rules_fast"
        driver_trace = fast.details.get("driver_intent_trace")
        trace = _minimal_trace(
            question=question,
            intent=intent,
            spoken=fast.text,
            tool_rows=[],
            llm_calls=[],
            facts=facts,
            fallback_reason=fast_fallback,
            orchestration_ms=orchestration_ms,
            timings=OrchestratorTimings(),
        )
        trace["fast_path"] = True
        if not trace.get("evidence"):
            trace["evidence"] = ["rules:fast_path"]
        if isinstance(driver_trace, dict):
            trace["driver_intent"] = driver_trace
        if write_trace:
            try:
                append_trace_record(trace)
            except (OSError, ValueError):
                pass
        rival_ref = _lap_rival_ref_from_answer(intent, question, fast)
        _note_dialogue_turn(
            dialogue,
            question,
            fast.text,
            intent,
            lap=_live_lap_int(facts),
        )
        dialogue.note_turn_context(
            intent, question, rival=rival_ref, live_lap=_live_lap_int(facts)
        )
        return OrchestratorTurnResult(
            text=fast.text,
            tool_rows=trace.get("tools_called") or [],
            llm_calls=[],
            fallback_reason=fast_fallback,
            intent=intent,
            orchestration_ms=orchestration_ms,
            timings=OrchestratorTimings(),
            trace_record=trace,
        )
    from telemetry.voice_talkback.understand import understand as v2_understand

    rules_intent = v2_understand(question).intent
    try:
        intent = controller.classify_intent(question, dialogue)
    except Exception:
        from telemetry.engineer_v2.llm import FakeLlm

        intent = FakeLlm().classify_intent(question, dialogue)
    _RULES_PIN = frozenset(
        {
            "TARGET_LAP_TIME",
            "GAP_TARGET",
            "GAP_LEADER",
            "GAP_AHEAD",
            "GAP_BEHIND",
            "GAP_TREND",
            "RIVAL_LAP_DELTA",
            "OPPONENT_LAP",
            "LAP_TIME_AHEAD",
            "PLAYER_LAP_HISTORY",
            "PLAYER_PACE",
            "FASTEST_LAP",
            "PACE_AHEAD",
            "CAR_BEHIND",
            "CAR_AHEAD",
            "DRIVER_PIT_INTENT",
            "TYRE_CHOICE_NOW",
            "TYRE_STATUS",
            "DAMAGE_STATUS",
            "CURRENT_STRATEGY",
            "NEXT_PLANNED_STOP",
            "PIT_WINDOW",
            "SHOULD_BOX",
            "WHY_STOPS",
            "PIT_PROPOSAL",
            "RIVAL_INFO",
        }
    )
    if rules_intent in _RULES_PIN:
        intent = rules_intent
    elif rules_intent == "DRIVER_LOOKUP" and re.search(
        r"\b(where is|dove)\b", str(question or ""), re.I
    ):
        intent = rules_intent
    stability_at_start = _turn_stability_token(facts)
    session = ToolSession.for_turn(
        snapshot=snapshot,
        brief=brief,
        shadow=shadow if isinstance(shadow, dict) else None,
        question=question,
        facts=facts,
    )
    deadline = started + max(0.0, float(deadline_s))
    from telemetry.engineer_v2.orchestrator_prompt import build_orchestrator_messages

    messages = build_orchestrator_messages(question, dialogue=dialogue, facts=facts)
    tools = tool_openai_definitions()
    tool_rows: list[dict[str, Any]] = []
    llm_calls: list[dict[str, Any]] = []
    spoken = ""
    fallback: Optional[str] = None
    suppressed = False
    timings = OrchestratorTimings()
    llm_rounds: list[float] = []

    prefetch_ms = _inject_prefetch(
        messages,
        names=prefetch_tool_names(intent, question),
        session=session,
        deadline=deadline,
        tool_rows=tool_rows,
    )
    timings.tool_exec_ms += prefetch_ms

    for _round in range(MAX_MODEL_ROUNDS):
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            fallback = "timeout"
            break
        round_started = time.perf_counter()
        try:
            model_round = controller.complete_round(messages, tools, timeout_s=remaining)
        except Exception:
            fallback = "controller_error"
            break
        llm_round_ms = (time.perf_counter() - round_started) * 1000.0
        llm_rounds.append(llm_round_ms)
        if time.perf_counter() >= deadline:
            fallback = "timeout"
            break
        if model_round.content:
            role = "speak"
        elif _round == 0:
            role = "prefetch"
        else:
            role = "speak"
        if model_round.usage:
            usage_ms = float(model_round.usage.get("latency_ms") or llm_round_ms)
            llm_rounds[-1] = usage_ms
            llm_calls.append({**model_round.usage, "role": role})
        else:
            llm_calls.append(
                {
                    "model": "scripted",
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "est_cost_usd": 0.0,
                    "latency_ms": round(llm_round_ms, 3),
                    "role": role,
                }
            )
        if model_round.content:
            spoken = " ".join(model_round.content.split())
            messages.append({"role": "assistant", "content": spoken})
            break
        if not model_round.tool_calls:
            fallback = "empty_round"
            break
        assistant_tools, tool_messages, tool_ms = _execute_tool_calls_parallel(
            model_round.tool_calls,
            session=session,
            deadline=deadline,
            tool_rows=tool_rows,
        )
        timings.tool_exec_ms += tool_ms
        messages.append({"role": "assistant", "tool_calls": assistant_tools})
        messages.extend(tool_messages)

    timings.llm_round_ms = tuple(llm_rounds)
    facts_map = _facts_mapping(facts)
    requested_slots = extract_request_slots(question)
    language = answer_language(question)
    if requested_slots and fallback not in ("timeout", "controller_error"):
        missing = uncovered_slots(spoken, requested_slots) if spoken else list(requested_slots)
        if missing or not spoken.strip():
            composed = compose_multipart_answer(requested_slots, tool_rows, language=language)
            if composed:
                grounded_rows = _enrich_tool_rows_for_grounding(tool_rows)
                if tool_results_grounded(
                    composed, grounded_rows, facts=facts_map, question=question, intent=intent
                ):
                    from telemetry.engineer_v2.orchestrator_guards import apply_orchestrator_guards

                    scoped = apply_orchestrator_guards(composed, facts, tool_rows=tool_rows)
                    if scoped and not scoped.startswith("The call isn't current"):
                        spoken = scoped
                        fallback = None
                    elif not spoken:
                        fallback = fallback or "phase5_text"
                elif not spoken.strip():
                    fallback = fallback or "grounding"
    ground_rows = _enrich_tool_rows_for_grounding(tool_rows)
    rejected_draft: Optional[str] = None
    if not fallback and spoken:
        accepted, violation = _validate_spoken_line(
            spoken,
            ground_rows=ground_rows,
            facts_map=facts_map,
            facts=facts,
            tool_rows=tool_rows,
            question=question,
            intent=intent,
        )
        if violation:
            rejected_draft = spoken
            regen = _regenerate_spoken(
                messages,
                tools,
                violation=violation,
                controller=controller,
                deadline=deadline,
                llm_calls=llm_calls,
                llm_rounds=llm_rounds,
            )
            if regen:
                accepted, violation = _validate_spoken_line(
                    regen,
                    ground_rows=ground_rows,
                    facts_map=facts_map,
                    facts=facts,
                    tool_rows=tool_rows,
                    question=question,
                    intent=intent,
                )
                if not violation:
                    spoken = regen
            if violation:
                fallback = violation
                spoken = accepted if accepted else ""
        else:
            spoken = accepted
    if tool_rows and (not spoken or fallback in ("timeout", "grounding", "empty_round")):
        from telemetry.engineer_v2.tool_fallback import compose_tool_fallback, polish_driver_speech

        composed = compose_tool_fallback(
            question, intent, tool_rows, snapshot=snapshot, brief=brief
        )
        if composed and tool_results_grounded(
            composed, ground_rows, facts=facts_map, question=question, intent=intent
        ):
            spoken = composed
            fallback = None if fallback == "timeout" else fallback
    if _turn_stability_token(facts) != stability_at_start:
        fallback = "stale_critical"
        spoken = ""
        suppressed = True

    if not spoken or fallback:
        reason = fallback or "no_speech"
        if reason == "stale_critical":
            spoken = ""
            suppressed = True
        else:
            from telemetry.engineer_v2.tool_fallback import fallback_utterance_for_turn

            spoken = fallback_utterance_for_turn(
                question,
                intent,
                tool_rows,
                facts,
                dialogue,
                snapshot,
                brief,
                shadow,
                reason,
                conversation_fallback=_fallback_utterance,
            )
        if not fallback:
            fallback = reason

    if spoken and not suppressed:
        brief_strategy = brief.get("strategy") if isinstance(brief, Mapping) else None
        spoken = _polish_final_reply(question, spoken, facts, strategy=brief_strategy)

    if not suppressed:
        _note_dialogue_turn(
            dialogue,
            question,
            spoken,
            intent,
            lap=_live_lap_int(facts),
        )
        dialogue.note_turn_context(
            intent,
            question,
            live_lap=_live_lap_int(facts),
        )

    orchestration_ms = (time.perf_counter() - started) * 1000.0
    timings.orchestration_wall_ms = orchestration_ms

    trace = _minimal_trace(
        question=question,
        intent=intent,
        spoken=spoken,
        tool_rows=tool_rows,
        llm_calls=llm_calls,
        facts=facts,
        fallback_reason=fallback,
        orchestration_ms=orchestration_ms,
        timings=timings,
        rejected_draft=rejected_draft,
    )
    if write_trace:
        try:
            append_trace_record(trace)
        except (OSError, ValueError):
            pass

    if suppressed:
        trace["suppressed"] = True

    return OrchestratorTurnResult(
        text=spoken,
        tool_rows=tool_rows,
        llm_calls=llm_calls,
        fallback_reason=fallback,
        intent=intent,
        orchestration_ms=orchestration_ms,
        timings=timings,
        trace_record=trace,
        suppressed=suppressed,
    )


def orchestrator_enabled() -> bool:
    return tools_v2_enabled()


__all__ = [
    "MAX_MODEL_ROUNDS",
    "EmptyToolController",
    "OpenAiToolController",
    "OrchestratorTimings",
    "OrchestratorTurnResult",
    "ToolRound",
    "ToolScriptLlm",
    "orchestrator_enabled",
    "orchestrator_regen_budget_s",
    "_turn_stability_token",
    "run_tool_turn",
    "tool_openai_definitions",
    "tool_results_grounded",
    "tool_speak_max_tokens",
]