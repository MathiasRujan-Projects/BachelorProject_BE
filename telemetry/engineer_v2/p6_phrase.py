"""P6-7 proactive LLM phrasing — drop or rephrase only (ORCHESTRATOR_P6_DESIGN §6)."""
from __future__ import annotations

import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Protocol, Sequence

from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.llm import FakeLlm, _numbers_equal, phrasing_grounded
from telemetry.engineer_v2.speech_numbers import spoken_numeric_values
from telemetry.engineer_v2.tool_orchestrator import tool_results_grounded
from telemetry.engineer_v2.turn import live_llm_cap_s

_PROACTIVE_DROP = "__P6_DROP__"

_POLARITY_EN = frozenset({"faster", "slower", "earlier", "later", "undercut", "overcut"})
_POLARITY_IT_SIMPLE = frozenset({"prima", "dopo"})
_POLARITY_IT_COMPOUND = (
    ("più_veloce", re.compile(r"\bpiù\s+veloce\b", re.I)),
    ("più_lento", re.compile(r"\bpiù\s+lento\b", re.I)),
)
_OPPOSES = (
    ("faster", "slower"),
    ("earlier", "later"),
    ("undercut", "overcut"),
    ("prima", "dopo"),
    ("più_veloce", "più_lento"),
)


def p6_llm_phrasing_enabled() -> bool:
    return os.environ.get("F1_ENGINEER_V2_P6_LLM", "0").strip().lower() in ("1", "true", "yes", "on")


class ProactivePhraseLlm(Protocol):
    def phrase_proactive(
        self,
        draft: str,
        *,
        facts: RaceFacts,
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


def _polarity_tokens(text: str) -> set[str]:
    lower = " ".join(str(text or "").split()).lower()
    found: set[str] = set()
    for token in _POLARITY_EN | _POLARITY_IT_SIMPLE:
        if re.search(rf"\b{re.escape(token)}\b", lower):
            found.add(token)
    for label, pattern in _POLARITY_IT_COMPOUND:
        if pattern.search(lower):
            found.add(label)
    return found


def proactive_polarity_matches(draft: str, phrased: str) -> bool:
    """Polarity/direction tokens in the rephrasing must match the draft exactly."""
    expected = _polarity_tokens(draft)
    if not expected:
        return True
    got = _polarity_tokens(phrased)
    if got != expected:
        return False
    for left, right in _OPPOSES:
        if left in got and right in got:
            return False
    return True


def proactive_numeric_values_match(draft: str, phrased: str) -> bool:
    """Spoken numeric value multiset must match between draft and phrased line."""
    left = sorted(spoken_numeric_values(draft))
    right = sorted(spoken_numeric_values(phrased))
    if len(left) != len(right):
        return False
    return all(_numbers_equal(a, b) for a, b in zip(left, right))


def proactive_phrase_meaning_ok(
    phrased: str,
    draft: str,
    facts: RaceFacts,
    tool_rows: Sequence[Mapping[str, Any]],
) -> bool:
    allowed = facts.public()
    if not proactive_numeric_values_match(draft, phrased):
        return False
    if not proactive_polarity_matches(draft, phrased):
        return False
    if not phrasing_grounded(phrased, draft, allowed):
        return False
    if tool_rows and not tool_results_grounded(phrased, tool_rows, facts=allowed):
        return False
    return True


def apply_proactive_llm_phrasing(
    draft: str,
    facts: RaceFacts,
    *,
    tool_rows: Optional[Sequence[Mapping[str, Any]]] = None,
    llm: Optional[ProactivePhraseLlm] = None,
    tick_started: Optional[float] = None,
) -> ProactivePhraseOutcome:
    """Rephrase or drop a single proactive line. Never invents facts beyond ``draft``."""
    text = str(draft or "").strip()
    rows = tuple(tool_rows or ())
    if not text or not p6_llm_phrasing_enabled():
        return ProactivePhraseOutcome(text, False, (), "kept")
    started = float(tick_started if tick_started is not None else time.perf_counter())
    remaining = max(0.0, live_llm_cap_s() - (time.perf_counter() - started))
    if remaining <= 0:
        return ProactivePhraseOutcome(text, False, (), "kept")
    model = llm if llm is not None else FakeLlm()
    phrased_raw = ""
    llm_ms = 0.0
    try:
        call_started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(model.phrase_proactive, text, facts=facts, timeout_s=remaining)
            phrased_raw = future.result(timeout=remaining)
        llm_ms = (time.perf_counter() - call_started) * 1000.0
    except (FuturesTimeout, TimeoutError):
        return ProactivePhraseOutcome(
            text,
            False,
            (_llm_call_record(text, "", dropped=False, latency_ms=round(remaining * 1000, 3), reason="timeout"),),
            "kept",
        )
    phrased = str(phrased_raw or "").strip()
    if not phrased or phrased == _PROACTIVE_DROP:
        return ProactivePhraseOutcome(
            "",
            True,
            (
                _llm_call_record(
                    text,
                    phrased or _PROACTIVE_DROP,
                    dropped=True,
                    latency_ms=round(llm_ms, 3),
                ),
            ),
            "dropped",
        )
    if not proactive_phrase_meaning_ok(phrased, text, facts, rows):
        return ProactivePhraseOutcome(
            text,
            False,
            (
                _llm_call_record(
                    text,
                    phrased,
                    dropped=False,
                    latency_ms=round(llm_ms, 3),
                    reason="grounding",
                ),
            ),
            "kept",
        )
    return ProactivePhraseOutcome(
        phrased,
        False,
        (_llm_call_record(text, phrased, dropped=False, latency_ms=round(llm_ms, 3)),),
        "kept",
        used_phrasing=True,
        grounding_passed=True,
    )


def _llm_call_record(
    draft: str,
    phrased: str,
    *,
    dropped: bool,
    latency_ms: float = 0,
    reason: Optional[str] = None,
) -> dict[str, Any]:
    prompt_tokens = len(draft.split())
    completion_tokens = 0 if dropped else len(phrased.split())
    row: dict[str, Any] = {
        "model": "fake",
        "role": "proactive_phrase",
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "est_cost_usd": 0.0,
        "latency_ms": latency_ms,
    }
    if reason:
        row["reason"] = reason
    return row


__all__ = [
    "ProactivePhraseOutcome",
    "ProactivePhraseLlm",
    "apply_proactive_llm_phrasing",
    "p6_llm_phrasing_enabled",
    "proactive_numeric_values_match",
    "proactive_polarity_matches",
    "proactive_phrase_meaning_ok",
]