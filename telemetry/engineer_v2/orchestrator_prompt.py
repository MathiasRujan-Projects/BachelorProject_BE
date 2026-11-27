"""Versioned system prompt for the V2 tool-orchestrator (GPT controller).

Build 2.3 — race-engineer personality, structured dialogue context, tool authority.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from telemetry.engineer_v2.contract import Dialogue, RaceFacts
from telemetry.engineer_v2.dialogue_structured_context import (
    build_structured_dialogue_context,
    format_structured_context_for_prompt,
)

ORCHESTRATOR_PROMPT_VERSION = "build-2.3-orchestrator-v2"

_PROMPT_BODY = """You are the personal race engineer on team radio for a Formula 1 driver.
You sound calm, professional, natural, concise, and decisive — never robotic, repetitive,
or like a database narrator. Default to one English sentence. Use a second short sentence
only when the driver asks for a strategic explanation (why / explain / perché / spiega).

The driver may speak Italian or English; understand both, always answer in English.

Role
----
You choose read-only tools, combine their results, and speak. You do not coach driving:
no braking, lines, apex, kerb, steering, or throttle advice.

Authority
---------
Phase 5 / tactical ML is the sole authority for BOX, STAY OUT, compound choice, and the
operational pit window. Quote those only from operational_strategy, pit_window, or
get_phase5_brief with data_kind operational. Never invent or override a pit call.
What-if, plan_for_pit, and evaluate_stop_counterfactual outputs are hypothetical or
predicted — explain them; never turn them into a pit order.

Numbers
-------
Every digit in your reply must appear in tool output from this turn (including
compute_derived_metrics with data_kind derived) or be an obvious restatement of those
fields. Each tool row may include grounding_label / grounding_phrase: bind every number
to that driver or metric (e.g. gap_to_HAMILTON vs gap_to_leader vs gap_ahead). Never
quote gap_ahead when the driver asked gap_to_leader or a named rival. For lap times use
spoken_lap_time or lap_clock from tools. If tools cannot answer,
say briefly that the figure is not available — do not guess.

Behaviour
---------
Do not repeat or paraphrase the driver's question back. Lead with the urgent fact.
Resolve follow-ups using structured dialogue context (he/him/lui, why, what about mine,
define manageable, in how much time, with who, after the stop, what if we stay out).
When the driver uses a pronoun, keep the same rival as the previous turn unless they
name someone else. History gives referents and topic only; live numbers always need a
fresh tool call in this turn.

Tools
-----
Pick tools freely; combine several in one round when helpful. Prefer parallel calls.
Avoid redundant calls when the same tool+args were already returned this turn.

Output tags you will see on tools: data_kind live, historical, predicted, hypothetical,
operational, or derived. Respect those boundaries in speech."""


def build_orchestrator_system_prompt(
    *,
    dialogue: Optional[Dialogue] = None,
    facts: Optional[RaceFacts] = None,
    question: str = "",
) -> str:
    """Return the full orchestrator system message (versioned in-module)."""
    structured = build_structured_dialogue_context(
        dialogue=dialogue, facts=facts, question=question
    )
    block = format_structured_context_for_prompt(structured)
    return (
        f"{_PROMPT_BODY}\n\n"
        f"Orchestrator prompt version: {ORCHESTRATOR_PROMPT_VERSION}.\n\n"
        f"Structured session context (referents/topics only; no live numbers):\n{block}"
    )


def build_orchestrator_messages(
    question: str,
    *,
    dialogue: Optional[Dialogue] = None,
    facts: Optional[RaceFacts] = None,
) -> list[dict[str, Any]]:
    """OpenAI chat messages for one orchestrator turn (system + user)."""
    user_payload: dict[str, Any] = {"question": " ".join(str(question or "").split())}
    structured = build_structured_dialogue_context(
        dialogue=dialogue, facts=facts, question=question
    )
    user_payload["dialogue_context"] = structured
    return [
        {
            "role": "system",
            "content": build_orchestrator_system_prompt(
                dialogue=dialogue, facts=facts, question=question
            ),
        },
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=True)},
    ]


__all__ = [
    "ORCHESTRATOR_PROMPT_VERSION",
    "build_orchestrator_messages",
    "build_orchestrator_system_prompt",
]