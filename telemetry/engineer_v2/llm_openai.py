"""OpenAI Chat Completions behind :class:`~telemetry.engineer_v2.llm.LlmProvider`.

Reads ``OPENAI_API_KEY`` (or ``OPEN_AI_API_KEY``) only at call time. A missing
key raises :class:`OpenAiLlmMissingKeyError` so the caller can fall back to
:class:`~telemetry.engineer_v2.llm.FakeLlm`. No retry; one timeout-bound POST.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.llm import UNKNOWN, _rules

_CHAT_URL = "https://api.openai.com/v1/chat/completions"

_TURN_CLASSES = frozenset({"suggestion", "concern", "question", "instruction"})

_V2_INTENTS = (
    "UNKNOWN",
    "TYRE_STATUS",
    "EXTEND_STINT",
    "GAP_BEHIND",
    "GAP_AHEAD",
    "CAR_BEHIND",
    "CAR_AHEAD",
    "PACE",
    "PACE_BEHIND",
    "PACE_AHEAD",
    "SHOULD_BOX",
    "FUEL",
    "ERS",
    "POSITION",
    "LAPS_REMAINING",
    "RACE_CONTROL",
    "WEATHER",
    "FULL_UPDATE",
    "REPEAT",
    "RIVAL_INFO",
    "OTHER_DRIVER",
)

# USD per 1M tokens — verify against https://openai.com/api/pricing before billing.
# Labelled "to verify"; not fetched at runtime.
_PRICE_PER_MILLION_TOKENS: dict[str, dict[str, Any]] = {
    "gpt-4.1-mini": {
        "input": 0.40,
        "output": 1.60,
        "source": "OpenAI API pricing (documented 2025-04)",
        "as_of": "2025-11-14 (to verify)",
    },
    "gpt-4o-mini": {
        "input": 0.15,
        "output": 0.60,
        "source": "OpenAI API pricing (documented 2025-04)",
        "as_of": "2025-11-14 (to verify)",
    },
}


class OpenAiLlmMissingKeyError(Exception):
    """No API key in the environment at call time."""


class OpenAiLlmError(Exception):
    """HTTP, timeout, or malformed response."""


@dataclass
class OpenAiLlmConfig:
    """Explicit provider settings. Environment is read only for the API key and optional model."""

    model: str = ""
    temperature: float = 0.2
    max_tokens_classify: int = 64
    max_tokens_phrase: int = 72
    timeout_s: float = 1.5
    price_table: Mapping[str, Mapping[str, Any]] = field(default_factory=lambda: _PRICE_PER_MILLION_TOKENS)

    def resolved_model(self) -> str:
        if self.model.strip():
            return self.model.strip()
        return (os.getenv("F1_ENGINEER_V2_MODEL") or "gpt-4.1-mini").strip()


@dataclass
class LlmUsage:
    llm_ms: float
    prompt_tokens: int
    completion_tokens: int
    model: str


def api_key() -> Optional[str]:
    for name in ("OPENAI_API_KEY", "OPEN_AI_API_KEY"):
        raw = os.getenv(name)
        if raw and raw.strip():
            return raw.strip()
    return None


def estimate_cost(prompt_tokens: int, completion_tokens: int, model: str, *, table: Optional[Mapping[str, Any]] = None) -> float:
    """Return estimated USD for one completion. Prices are labelled to verify offline."""
    source = table if table is not None else _PRICE_PER_MILLION_TOKENS
    row = source.get(model) or source.get("gpt-4.1-mini") or {}
    inp = float(row.get("input") or 0.0)
    out = float(row.get("output") or 0.0)
    return (max(0, int(prompt_tokens)) * inp + max(0, int(completion_tokens)) * out) / 1_000_000.0


def _dialogue_context(dialogue: Any) -> dict[str, Any]:
    if dialogue is None:
        return {"last_referent": None, "recent_questions": [], "recent_spoken": []}
    recent_q = list(getattr(dialogue, "recent_questions", None) or [])[-4:]
    spoken = []
    for item in list(getattr(dialogue, "recent_spoken", None) or [])[-4:]:
        spoken.append(
            {
                "topic": getattr(item, "topic", ""),
                "text": getattr(item, "text", ""),
            }
        )
    return {
        "last_referent": getattr(dialogue, "last_referent", None),
        "recent_questions": recent_q,
        "recent_spoken": spoken,
    }


def _classify_system() -> str:
    intents = ", ".join(_V2_INTENTS)
    turns = ", ".join(sorted(_TURN_CLASSES))
    return (
        "You label one driver radio turn for a Formula 1 race engineer stack. "
        "Reply with JSON only: {\"intent\": string, \"turn_class\": string}. "
        f"intent must be one of: {intents}. "
        f"turn_class must be one of: {turns}. "
        "question: the driver asks for information. "
        "instruction: the driver orders an action (box now, extend, push). "
        "concern: the driver reports a problem or worry without a clear question. "
        "suggestion: the driver offers a strategy idea. "
        "Do not include numbers, gaps, or pit advice in the JSON."
    )


def _phrase_system() -> str:
    return (
        "You are the calm race engineer on the team radio. "
        "Answer in English only. "
        "Rewrite the draft as one short natural sentence, the way it would be said on the radio. "
        "Example shape, only when those facts are already in the draft: "
        "'Tyres look good, twenty-seven percent wear on the mediums, twelve laps in.' "
        "You may ONLY use numbers and facts that appear in facts_allowed or the draft. "
        "Do not say a fact is unavailable, missing, or not current unless the draft already says that. "
        "Never add a pit call, box, pit, or stay-out wording unless those words are already in the draft. "
        "If the draft quotes the Phase 5 call, repeat that wording exactly; do not invent a new call. "
        "Plain text only. No markdown."
    )


def _post_json(body: dict[str, Any], key: str, timeout: float) -> tuple[dict[str, Any], float]:
    from telemetry.tls import context as tls_context

    req = urllib.request.Request(
        _CHAT_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    started = time.perf_counter()
    try:
        ctx = tls_context()
        if (os.getenv("F1_HTTP_REUSE") or "0").strip().lower() in {"1", "true", "yes", "on"}:
            from telemetry.http_reuse import urlopen as _reuse_urlopen

            opened = _reuse_urlopen(req, timeout, context=ctx)
        else:
            opened = urllib.request.urlopen(req, timeout=timeout, context=ctx)
        with opened as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise OpenAiLlmError(f"OpenAI request failed ({exc.code})") from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        raise OpenAiLlmError("OpenAI request failed") from exc
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if not isinstance(payload, dict):
        raise OpenAiLlmError("OpenAI request failed")
    return payload, elapsed_ms


def _usage_from(payload: dict[str, Any], model: str, llm_ms: float) -> LlmUsage:
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    return LlmUsage(
        llm_ms=llm_ms,
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        model=model,
    )


def _assistant_text(payload: dict[str, Any]) -> str:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    text = message.get("content") if isinstance(message, dict) else None
    return str(text or "").strip()


class OpenAiLlmProvider:
    """Chat Completions for intent labelling and draft phrasing."""

    def __init__(self, config: Optional[OpenAiLlmConfig] = None) -> None:
        self._config = config or OpenAiLlmConfig()
        self._dialogue: Any = None
        self.last_turn_class: Optional[str] = None
        self.last_classify_usage: Optional[LlmUsage] = None
        self.last_phrase_usage: Optional[LlmUsage] = None
        self.last_proactive_usage: Optional[LlmUsage] = None

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        self._dialogue = dialogue
        key = api_key()
        if not key:
            raise OpenAiLlmMissingKeyError("OPENAI_API_KEY is not set")
        model = self._config.resolved_model()
        user_payload = {
            "question": " ".join(str(question or "").split())[:400],
            "dialogue": _dialogue_context(dialogue),
        }
        body = {
            "model": model,
            "temperature": self._config.temperature,
            "max_tokens": self._config.max_tokens_classify,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": _classify_system()},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=True)},
            ],
        }
        payload, llm_ms = _post_json(body, key, self._config.timeout_s)
        self.last_classify_usage = _usage_from(payload, model, llm_ms)
        parsed: dict[str, Any] = {}
        raw = _assistant_text(payload)
        if raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = {}
        intent = str(parsed.get("intent") or "").strip().upper()
        if intent not in _V2_INTENTS:
            intent = _rules(question)
        turn = str(parsed.get("turn_class") or "").strip().lower()
        self.last_turn_class = turn if turn in _TURN_CLASSES else "question"
        return intent

    def phrase(self, draft: str, facts_allowed: Mapping[str, Any]) -> str:
        key = api_key()
        if not key:
            raise OpenAiLlmMissingKeyError("OPENAI_API_KEY is not set")
        model = self._config.resolved_model()
        allowed = {str(k): facts_allowed[k] for k in facts_allowed}
        user_payload = {
            "draft": " ".join(str(draft or "").split()),
            "facts_allowed": allowed,
            "dialogue": _dialogue_context(self._dialogue),
        }
        body = {
            "model": model,
            "temperature": self._config.temperature,
            "max_tokens": self._config.max_tokens_phrase,
            "messages": [
                {"role": "system", "content": _phrase_system()},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=True)},
            ],
        }
        payload, llm_ms = _post_json(body, key, self._config.timeout_s)
        self.last_phrase_usage = _usage_from(payload, model, llm_ms)
        spoken = _assistant_text(payload)
        if not spoken:
            raise OpenAiLlmError("empty phrase response")
        return spoken

    def choose_proactive_variant(
        self,
        *,
        variant_ids: list[str] | tuple[str, ...],
        detector_id: str = "",
        timeout_s: Optional[float] = None,
    ) -> str:
        key = api_key()
        if not key:
            raise OpenAiLlmMissingKeyError("OPENAI_API_KEY is not set")
        model = self._config.resolved_model()
        allowed = ", ".join(str(v) for v in variant_ids)
        system = (
            "You choose a proactive race-engineer radio variant. "
            "Reply with JSON only: "
            '{"decision":"keep"|"drop","variant_id":string,"priority":"normal"|"urgent","reason":string}. '
            f"variant_id must be one of: {allowed}."
        )
        user = json.dumps(
            {"detector_id": detector_id, "variant_ids": list(variant_ids)},
            ensure_ascii=True,
        )
        body = {
            "model": model,
            "temperature": 0.0,
            "max_tokens": 96,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        wait = float(timeout_s if timeout_s is not None else self._config.timeout_s)
        payload, llm_ms = _post_json(body, key, wait)
        self.last_proactive_usage = _usage_from(payload, model, llm_ms)
        raw = _assistant_text(payload)
        if not raw:
            raise OpenAiLlmError("empty proactive variant response")
        return raw


def rules_intent_fallback(question: str, dialogue: Any = None) -> str:
    """Offline intent when the provider is unavailable."""
    intent = _rules(question)
    if intent != "PACE":
        return intent
    referent = getattr(dialogue, "last_referent", None)
    if referent == "car_behind":
        return "PACE_BEHIND"
    if referent == "car_ahead":
        return "PACE_AHEAD"
    return intent or UNKNOWN