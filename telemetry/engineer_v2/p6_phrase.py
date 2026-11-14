"""P6-7 proactive LLM phrasing — drop or rephrase only (ORCHESTRATOR_P6_DESIGN §6)."""
from __future__ import annotations

import atexit
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Protocol, Sequence

from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.llm import FakeLlm, phrasing_grounded
from telemetry.engineer_v2.tool_orchestrator import tool_results_grounded
from telemetry.engineer_v2.turn import live_llm_cap_s

_PROACTIVE_DROP = "__P6_DROP__"
_PROACTIVE_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="p6-phrase")

atexit.register(lambda: _PROACTIVE_EXECUTOR.shutdown(wait=False, cancel_futures=True))

_NEGATION = re.compile(r"\b(not|never|no|non|mai|n't)\b", re.I)
_HEDGE = re.compile(
    r"\b(maybe|perhaps|but|doubt|ignore|forse|ma|però)\b",
    re.I,
)
_STRATEGY_PHRASES = (
    ("pit", re.compile(r"\bpit\b", re.I)),
    ("box", re.compile(r"\bbox\b", re.I)),
    ("stay out", re.compile(r"\bstay\s+out\b", re.I)),
    ("push", re.compile(r"\bpush\b", re.I)),
    ("should", re.compile(r"\bshould\b", re.I)),
    ("dovremmo", re.compile(r"\bdovremmo\b", re.I)),
    ("rientra", re.compile(r"\brientra\b", re.I)),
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
    draft_text: str = ""


def proactive_paraphrase_style_ok(phrased: str, draft: str) -> bool:
    """Constrain free paraphrase: one sentence, no negation/hedges, no new strategy verbs, length cap."""
    spoken = " ".join(str(phrased or "").split())
    base = " ".join(str(draft or "").split())
    if not spoken or not base:
        return False
    trimmed = spoken.rstrip()
    if re.search(r"(?<!\d)[.!?](?!\d)\S", trimmed):
        return False
    if len(re.findall(r"(?<!\d)[!?](?!\d)", trimmed)) > 0:
        return False
    lower = spoken.lower()
    draft_lower = base.lower()
    if _NEGATION.search(lower):
        return False
    if _HEDGE.search(lower):
        return False
    if len(spoken) > len(base) * 1.4:
        return False
    for _label, pattern in _STRATEGY_PHRASES:
        if pattern.search(lower) and not pattern.search(draft_lower):
            return False
    return True


def proactive_phrase_meaning_ok(
    phrased: str,
    draft: str,
    facts: RaceFacts,
    tool_rows: Sequence[Mapping[str, Any]],
) -> bool:
    if not tool_rows:
        return False
    if not proactive_paraphrase_style_ok(phrased, draft):
        return False
    allowed = facts.public()
    if not phrasing_grounded(phrased, draft, allowed):
        return False
    if not tool_results_grounded(phrased, tool_rows, facts=allowed):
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
        return ProactivePhraseOutcome(text, False, (), "kept", draft_text=text)
    started = float(tick_started if tick_started is not None else time.perf_counter())
    remaining = max(0.0, live_llm_cap_s() - (time.perf_counter() - started))
    if remaining <= 0:
        return ProactivePhraseOutcome(text, False, (), "kept", draft_text=text)
    model = llm if llm is not None else FakeLlm()
    phrased_raw = ""
    llm_ms = 0.0
    call_started = time.perf_counter()
    future = _PROACTIVE_EXECUTOR.submit(model.phrase_proactive, text, facts=facts, timeout_s=remaining)
    try:
        phrased_raw = future.result(timeout=remaining)
        llm_ms = (time.perf_counter() - call_started) * 1000.0
    except (FuturesTimeout, TimeoutError):
        future.cancel()
        return ProactivePhraseOutcome(
            text,
            False,
            (_llm_call_record(text, "", dropped=False, latency_ms=round(remaining * 1000, 3), reason="timeout"),),
            "kept",
            draft_text=text,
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
            draft_text=text,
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
            draft_text=text,
        )
    return ProactivePhraseOutcome(
        phrased,
        False,
        (_llm_call_record(text, phrased, dropped=False, latency_ms=round(llm_ms, 3)),),
        "kept",
        used_phrasing=True,
        grounding_passed=True,
        draft_text=text,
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
    "proactive_paraphrase_style_ok",
    "proactive_phrase_meaning_ok",
]