"""P6-7 proactive LLM — structured variant selection only (ORCHESTRATOR_P6_DESIGN §6)."""
from __future__ import annotations

import atexit
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Protocol, Sequence

from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.llm import FakeLlm
from telemetry.engineer_v2.p6_render import (
    ProactiveRenderContext,
    build_proactive_render_context,
    p6_proactive_language,
    proactive_variant_ids_for_language,
    render_localized_proactive,
    render_proactive_variant,
)
from telemetry.engineer_v2.p6_grounding import proactive_results_grounded
from telemetry.engineer_v2.turn import live_llm_cap_s

_PROACTIVE_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="p6-phrase")

atexit.register(lambda: _PROACTIVE_EXECUTOR.shutdown(wait=False, cancel_futures=True))

_ALLOWED_RESPONSE_KEYS = frozenset({"decision", "variant_id", "priority", "reason"})
_VALID_DECISIONS = frozenset({"keep", "drop"})
_VALID_PRIORITIES = frozenset({"low", "normal", "high"})


def p6_llm_phrasing_enabled() -> bool:
    return os.environ.get("F1_ENGINEER_V2_P6_LLM", "0").strip().lower() in ("1", "true", "yes", "on")


class ProactiveCandidate(Protocol):
    detector_id: str
    evidence: tuple[str, ...]
    spoken_candidate: str


class ProactivePhraseLlm(Protocol):
    def choose_proactive_variant(
        self,
        *,
        variant_ids: Sequence[str],
        detector_id: str,
        timeout_s: Optional[float] = None,
    ) -> str: ...


@dataclass(frozen=True)
class ProactivePhraseOutcome:
    spoken_text: str
    dropped: bool
    llm_calls: tuple[dict[str, Any], ...]
    disposition: str
    used_phrasing: bool = False
    grounding_passed: bool = False
    draft_text: str = ""
    selection_reason: Optional[str] = None


@dataclass(frozen=True)
class _ParsedChoice:
    decision: str
    variant_id: str
    priority: str
    reason: str


def _parse_proactive_json(raw: str, allowed_variant_ids: frozenset[str]) -> tuple[Optional[_ParsedChoice], Optional[str]]:
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return None, "invalid_json"
    if not isinstance(obj, dict):
        return None, "invalid_json"
    extra = set(obj.keys()) - _ALLOWED_RESPONSE_KEYS
    if extra:
        return None, "extra_field"
    decision = obj.get("decision")
    variant_id = obj.get("variant_id")
    priority = obj.get("priority")
    reason = obj.get("reason")
    if decision not in _VALID_DECISIONS:
        return None, "invalid_decision"
    if not isinstance(variant_id, str) or variant_id not in allowed_variant_ids:
        return None, "unknown_variant_id"
    if priority not in _VALID_PRIORITIES:
        return None, "invalid_priority"
    if not isinstance(reason, str):
        return None, "invalid_reason"
    return (
        _ParsedChoice(
            str(decision),
            variant_id,
            str(priority),
            " ".join(reason.split())[:240],
        ),
        None,
    )


def apply_proactive_llm_phrasing(
    candidate: Optional[ProactiveCandidate],
    facts: RaceFacts,
    *,
    tool_rows: Optional[Sequence[Mapping[str, Any]]] = None,
    fallback_draft: str = "",
    llm: Optional[ProactivePhraseLlm] = None,
    tick_started: Optional[float] = None,
) -> ProactivePhraseOutcome:
    """Select a vetted variant or drop. Spoken text is always template-rendered.

    Empty tool rows: ``keep`` needs grounding and falls back to draft. A valid
    ``drop`` is fail-safe (no spoken line) and is honored without tool rows;
    ``llm_calls`` records ``dropped`` plus the model ``reason`` for the trace.
    """
    rows = tuple(tool_rows or ())
    if candidate is None:
        text = str(fallback_draft or "").strip()
        return ProactivePhraseOutcome(text, False, (), "kept", draft_text=text)

    ctx = build_proactive_render_context(
        detector_id=candidate.detector_id,
        evidence=candidate.evidence,
        spoken_candidate=candidate.spoken_candidate,
        facts=facts,
    )
    language = p6_proactive_language()
    localized_draft = (
        render_localized_proactive(ctx, language=language)
        if ctx is not None
        else str(candidate.spoken_candidate or "").strip()
    )
    draft = localized_draft

    if not draft or ctx is None:
        return ProactivePhraseOutcome(draft, False, (), "kept", draft_text=draft)

    if not p6_llm_phrasing_enabled():
        return ProactivePhraseOutcome(localized_draft, False, (), "kept", draft_text=localized_draft)

    allowed_ids = frozenset(proactive_variant_ids_for_language(ctx.detector_id, language))
    started = float(tick_started if tick_started is not None else time.perf_counter())
    remaining = max(0.0, live_llm_cap_s() - (time.perf_counter() - started))
    if remaining <= 0:
        return ProactivePhraseOutcome(localized_draft, False, (), "kept", draft_text=localized_draft)

    model = llm if llm is not None else FakeLlm()
    call_started = time.perf_counter()
    future = _PROACTIVE_EXECUTOR.submit(
        model.choose_proactive_variant,
        variant_ids=tuple(sorted(allowed_ids)),
        detector_id=ctx.detector_id,
        timeout_s=remaining,
    )
    try:
        raw = future.result(timeout=remaining)
        llm_ms = (time.perf_counter() - call_started) * 1000.0
    except (FuturesTimeout, TimeoutError):
        future.cancel()
        return ProactivePhraseOutcome(
            localized_draft,
            False,
            (
                _llm_call_record(
                    localized_draft,
                    "",
                    dropped=False,
                    latency_ms=round(remaining * 1000, 3),
                    reason="timeout",
                ),
            ),
            "kept",
            draft_text=localized_draft,
        )

    parsed, parse_reason = _parse_proactive_json(str(raw or ""), allowed_ids)
    if parsed is None:
        return ProactivePhraseOutcome(
            localized_draft,
            False,
            (
                _llm_call_record(
                    localized_draft,
                    str(raw or "")[:500],
                    dropped=False,
                    latency_ms=round(llm_ms, 3),
                    reason=parse_reason,
                    llm=model,
                ),
            ),
            "kept",
            draft_text=localized_draft,
            selection_reason=parse_reason,
        )

    trace_reason = parsed.reason or None
    # Drop before grounding: silence is safe even when tool rows are missing.
    if parsed.decision == "drop":
        return ProactivePhraseOutcome(
            "",
            True,
            (
                _llm_call_record(
                    draft,
                    json.dumps(
                        {
                            "decision": "drop",
                            "variant_id": parsed.variant_id,
                            "priority": parsed.priority,
                            "reason": parsed.reason,
                        }
                    ),
                    dropped=True,
                    latency_ms=round(llm_ms, 3),
                    llm=model,
                ),
            ),
            "dropped",
            draft_text=draft,
            selection_reason=trace_reason,
        )

    rendered = render_proactive_variant(parsed.variant_id, ctx) or draft
    if not rows:
        return ProactivePhraseOutcome(
            "",
            True,
            (
                _llm_call_record(
                    draft,
                    rendered,
                    dropped=True,
                    latency_ms=round(llm_ms, 3),
                    reason="empty_tool_rows",
                    llm=model,
                ),
            ),
            "dropped",
            draft_text=draft,
            selection_reason=trace_reason or "empty_tool_rows",
        )

    allowed_facts = facts.public()
    if not proactive_results_grounded(
        rendered,
        rows,
        detector_id=ctx.detector_id,
        facts=allowed_facts,
    ):
        return ProactivePhraseOutcome(
            "",
            True,
            (
                _llm_call_record(
                    draft,
                    rendered,
                    dropped=True,
                    latency_ms=round(llm_ms, 3),
                    reason="grounding",
                    llm=model,
                ),
            ),
            "dropped",
            draft_text=draft,
            selection_reason=trace_reason or "grounding",
        )

    used = parsed.variant_id != "0"
    return ProactivePhraseOutcome(
            rendered,
            False,
            (
                _llm_call_record(
                    draft,
                    rendered,
                    dropped=False,
                    latency_ms=round(llm_ms, 3),
                    variant_id=parsed.variant_id,
                    priority=parsed.priority,
                    llm=model,
                ),
            ),
            "kept",
            used_phrasing=used,
            grounding_passed=True,
            draft_text=draft,
            selection_reason=trace_reason,
    )


def _proactive_usage_from_llm(
    llm: ProactivePhraseLlm,
    draft: str,
    completion: str,
) -> dict[str, Any]:
    from telemetry.engineer_v2.llm_openai import OpenAiLlmProvider, estimate_cost

    if isinstance(llm, OpenAiLlmProvider):
        usage = getattr(llm, "last_proactive_usage", None)
        if usage is not None:
            return {
                "model": usage.model,
                "prompt_tokens": int(usage.prompt_tokens),
                "completion_tokens": int(usage.completion_tokens),
                "est_cost_usd": round(
                    estimate_cost(usage.prompt_tokens, usage.completion_tokens, usage.model),
                    8,
                ),
            }
    return {
        "model": "fake",
        "prompt_tokens": len(draft.split()),
        "completion_tokens": len(completion.split()) if completion else 0,
        "est_cost_usd": 0.0,
    }


def _llm_call_record(
    draft: str,
    completion: str,
    *,
    dropped: bool,
    latency_ms: float = 0,
    reason: Optional[str] = None,
    variant_id: Optional[str] = None,
    priority: Optional[str] = None,
    llm: Optional[ProactivePhraseLlm] = None,
) -> dict[str, Any]:
    usage = _proactive_usage_from_llm(llm, draft, completion) if llm is not None else {
        "model": "fake",
        "prompt_tokens": len(draft.split()),
        "completion_tokens": len(completion.split()) if completion else 0,
        "est_cost_usd": 0.0,
    }
    row: dict[str, Any] = {
        "model": usage["model"],
        "role": "proactive_phrase",
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "est_cost_usd": usage["est_cost_usd"],
        "latency_ms": latency_ms,
    }
    if reason:
        row["reason"] = reason
    if variant_id:
        row["variant_id"] = variant_id
    if priority:
        row["priority"] = priority
    if dropped:
        row["dropped"] = True
    return row


__all__ = [
    "ProactivePhraseOutcome",
    "ProactivePhraseLlm",
    "apply_proactive_llm_phrasing",
    "p6_llm_phrasing_enabled",
]