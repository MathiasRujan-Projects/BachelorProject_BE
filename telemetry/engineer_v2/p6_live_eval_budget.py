"""Spend caps for P6-9 live eval (pre-call gate + recording)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Optional

from telemetry.engineer_v2.llm_openai import _PRICE_PER_MILLION_TOKENS, estimate_cost
from telemetry.engineer_v2.tts_log import _rate_per_char

P6_LIVE_PRICE_TABLE_DOC = "telemetry/engineer_v2/llm_openai.py _PRICE_PER_MILLION_TOKENS; tts F1_ENGINEER_V2_TTS_USD_PER_CHAR"


@dataclass
class LiveEvalCaps:
    max_turns: int = 5
    max_wall_s: float = 120.0
    max_calls_openai: int = 10
    max_calls_elevenlabs: int = 10
    max_tokens_per_call: int = 4096
    max_usd_total: float = 0.50


def live_eval_caps_from_env() -> LiveEvalCaps:
    def _int(name: str, default: int) -> int:
        try:
            return int(float(os.environ.get(name, str(default)).strip()))
        except ValueError:
            return default

    def _float(name: str, default: float) -> float:
        try:
            return float(os.environ.get(name, str(default)).strip())
        except ValueError:
            return default

    return LiveEvalCaps(
        max_turns=_int("F1_P6_LIVE_EVAL_MAX_TURNS", 5),
        max_wall_s=_float("F1_P6_LIVE_EVAL_MAX_WALL_S", 120.0),
        max_calls_openai=_int("F1_P6_LIVE_EVAL_MAX_OPENAI", 10),
        max_calls_elevenlabs=_int("F1_P6_LIVE_EVAL_MAX_ELEVENLABS", 10),
        max_tokens_per_call=_int("F1_P6_LIVE_EVAL_MAX_TOKENS", 4096),
        max_usd_total=_float("F1_P6_LIVE_EVAL_MAX_USD", 0.50),
    )


@dataclass
class LiveEvalBudget:
    caps: LiveEvalCaps
    openai_calls: int = 0
    elevenlabs_calls: int = 0
    total_usd: float = 0.0
    call_log: list[dict[str, Any]] = field(default_factory=list)
    aborted_reason: Optional[str] = None

    def estimate_openai_usd(self, *, prompt_tokens: int, completion_tokens: int, model: str) -> float:
        return estimate_cost(prompt_tokens, completion_tokens, model, table=_PRICE_PER_MILLION_TOKENS)

    def estimate_tts_usd(self, *, char_count: int) -> float:
        return max(0, int(char_count)) * _rate_per_char()

    def preflight_openai(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        model: str,
    ) -> Optional[str]:
        if self.aborted_reason:
            return self.aborted_reason
        if self.openai_calls >= self.caps.max_calls_openai:
            return "max_calls_openai"
        total_tokens = int(prompt_tokens) + int(completion_tokens)
        if total_tokens > self.caps.max_tokens_per_call:
            return "max_tokens_per_call"
        est = self.estimate_openai_usd(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model=model,
        )
        if self.total_usd + est > self.caps.max_usd_total + 1e-12:
            return "max_usd_total"
        return None

    def preflight_elevenlabs(self, *, char_count: int) -> Optional[str]:
        if self.aborted_reason:
            return self.aborted_reason
        if self.elevenlabs_calls >= self.caps.max_calls_elevenlabs:
            return "max_calls_elevenlabs"
        est = self.estimate_tts_usd(char_count=char_count)
        if self.total_usd + est > self.caps.max_usd_total + 1e-12:
            return "max_usd_total"
        return None

    def record_openai(
        self,
        *,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        latency_ms: float,
        role: str,
    ) -> None:
        cost = self.estimate_openai_usd(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model=model,
        )
        self.openai_calls += 1
        self.total_usd += cost
        self.call_log.append(
            {
                "provider": "openai",
                "role": role,
                "model": model,
                "prompt_tokens": int(prompt_tokens),
                "completion_tokens": int(completion_tokens),
                "latency_ms": round(float(latency_ms), 3),
                "est_cost_usd": round(cost, 8),
            }
        )

    def record_elevenlabs(self, *, char_count: int, latency_ms: float) -> None:
        cost = self.estimate_tts_usd(char_count=char_count)
        self.elevenlabs_calls += 1
        self.total_usd += cost
        self.call_log.append(
            {
                "provider": "elevenlabs",
                "tts_chars": int(char_count),
                "latency_ms": round(float(latency_ms), 3),
                "est_cost_usd": round(cost, 8),
            }
        )

    def abort(self, reason: str) -> None:
        self.aborted_reason = reason


__all__ = [
    "LiveEvalBudget",
    "LiveEvalCaps",
    "P6_LIVE_PRICE_TABLE_DOC",
    "live_eval_caps_from_env",
]