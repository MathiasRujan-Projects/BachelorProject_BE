"""P6-7 proactive LLM phrasing — drop or rephrase only (ORCHESTRATOR_P6_DESIGN §6)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Optional, Protocol

from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.llm import FakeLlm, phrasing_grounded

_PROACTIVE_DROP = "__P6_DROP__"


def p6_llm_phrasing_enabled() -> bool:
    return os.environ.get("F1_ENGINEER_V2_P6_LLM", "0").strip().lower() in ("1", "true", "yes", "on")


class ProactivePhraseLlm(Protocol):
    def phrase_proactive(self, draft: str, *, facts: RaceFacts) -> str: ...


@dataclass(frozen=True)
class ProactivePhraseOutcome:
    spoken_text: str
    dropped: bool
    llm_calls: tuple[dict[str, Any], ...]
    disposition: str


def apply_proactive_llm_phrasing(
    draft: str,
    facts: RaceFacts,
    *,
    llm: Optional[ProactivePhraseLlm] = None,
) -> ProactivePhraseOutcome:
    """Rephrase or drop a single proactive line. Never invents facts beyond ``draft``."""
    text = str(draft or "").strip()
    if not text or not p6_llm_phrasing_enabled():
        return ProactivePhraseOutcome(text, False, (), "kept")
    model = llm if llm is not None else FakeLlm()
    phrased = str(model.phrase_proactive(text, facts=facts) or "").strip()
    if not phrased or phrased == _PROACTIVE_DROP:
        return ProactivePhraseOutcome(
            "",
            True,
            (_llm_call_record(text, phrased or _PROACTIVE_DROP, dropped=True),),
            "dropped",
        )
    allowed = facts.public()
    if not phrasing_grounded(phrased, text, allowed):
        return ProactivePhraseOutcome(
            text,
            False,
            (_llm_call_record(text, phrased, dropped=True, reason="grounding"),),
            "kept",
        )
    return ProactivePhraseOutcome(
        phrased,
        False,
        (_llm_call_record(text, phrased, dropped=False),),
        "kept",
    )


def _llm_call_record(
    draft: str,
    phrased: str,
    *,
    dropped: bool,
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
        "latency_ms": 0,
    }
    if reason:
        row["reason"] = reason
    return row


__all__ = [
    "ProactivePhraseOutcome",
    "ProactivePhraseLlm",
    "apply_proactive_llm_phrasing",
    "p6_llm_phrasing_enabled",
]