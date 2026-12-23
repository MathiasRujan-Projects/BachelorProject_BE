"""Structured session context for the V2 tool-orchestrator (Build 2.3).

Replaces the flat \"last 3 questions + 2 replies\" snippet with referents,
topics, and strategy labels. Historical tool values are never treated as live;
the prompt instructs the model to re-call tools for numbers.
"""
from __future__ import annotations

import json
import re
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.contract import (
    REFERENT_CAR_AHEAD,
    REFERENT_CAR_BEHIND,
    REFERENT_PIT,
    REFERENT_TYRES,
    Dialogue,
    RaceFacts,
)

_SCENARIO_HINTS = (
    ("e se restiamo fuori", "stay_out_what_if"),
    ("restiamo fuori", "stay_out"),
    ("what if", "what_if"),
    ("what about", "follow_up"),
    ("and after the stop", "after_stop"),
    ("and after", "after_stop"),
    ("dopo lo stop", "after_stop"),
    ("stay out", "stay_out"),
    ("e se", "what_if"),
    ("perché", "why"),
    ("perche", "why"),
    ("spiega", "why"),
    ("lui", "rival_pronoun"),
)


def _live_lap(facts: Optional[RaceFacts]) -> Optional[int]:
    if facts is None or facts.live_lap is None:
        return None
    try:
        return int(facts.live_lap.value)
    except (TypeError, ValueError, AttributeError):
        return None


def _rival_summary(facts: Optional[RaceFacts], referent: Optional[str]) -> Optional[dict[str, Any]]:
    if facts is None or referent not in (REFERENT_CAR_AHEAD, REFERENT_CAR_BEHIND):
        return None
    car = facts.car_ahead if referent == REFERENT_CAR_AHEAD else facts.car_behind
    if car is None:
        return {"referent": referent, "status": "unknown"}
    return {
        "referent": referent,
        "name": car.name,
        "vehicle_idx": car.vehicle_idx,
        "position": car.position,
        "source": car.source,
    }


def _strategy_plan(facts: Optional[RaceFacts]) -> dict[str, Any]:
    if facts is None:
        return {"status": "unknown"}
    plan: dict[str, Any] = {
        "decision_fresh": bool(facts.decision_fresh),
        "authority": "phase5",
    }
    if facts.decision_fresh and facts.action:
        plan["operational_call_label"] = str(facts.action)
        if facts.reason:
            plan["reason_code"] = str(facts.reason).replace(" ", "_").lower()[:48]
    else:
        plan["operational_call_label"] = None
        plan["stale"] = True
    plan["figures_via_tools_only"] = True
    return plan


def _tyres_summary(facts: Optional[RaceFacts]) -> dict[str, Any]:
    if facts is None:
        return {"topic": REFERENT_TYRES, "figures_via_tools_only": True}
    label = None
    if facts.tyre_compound is not None and facts.tyre_compound.fresh:
        label = str(facts.tyre_compound.value)
    return {
        "topic": REFERENT_TYRES,
        "compound_label": label,
        "figures_via_tools_only": True,
    }


def _detect_scenario(question: str, dialogue: Dialogue) -> Optional[str]:
    folded = " ".join(str(question or "").lower().split())
    if re.search(r"\b(?:perch[eé]|perche|spiega|why|explain)\b", folded):
        return "why"
    for needle, label in _SCENARIO_HINTS:
        if needle in folded:
            return label
    if dialogue.last_referent == REFERENT_PIT and any(
        token in folded for token in ("why", "perché", "perche", "after", "dopo")
    ):
        return "pit_follow_up"
    return None


def _history_entries(dialogue: Dialogue, *, current_lap: Optional[int]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for topic_row in list(dialogue.recent_spoken or [])[-4:]:
        lap_at = getattr(topic_row, "lap_at_turn", None)
        stale = current_lap is not None and lap_at is not None and int(lap_at) != int(current_lap)
        entries.append(
            {
                "topic": getattr(topic_row, "topic", ""),
                "referent_only": True,
                "engineer_summary": (getattr(topic_row, "text", "") or "")[:160],
                "lap_at_turn": lap_at,
                "stale_for_live_numbers": bool(stale or lap_at is None),
            }
        )
    questions: list[dict[str, Any]] = []
    for q in list(dialogue.recent_questions or [])[-4:]:
        questions.append({"text": q[:160], "referent_only": True})
    return [{"driver_questions": questions, "engineer_replies": entries}]


def build_structured_dialogue_context(
    *,
    dialogue: Optional[Dialogue],
    facts: Optional[RaceFacts],
    question: str,
) -> dict[str, Any]:
    """JSON-safe context block for the orchestrator system/user messages."""
    dlg = dialogue or Dialogue()
    lap = _live_lap(facts)
    ctx: dict[str, Any] = {
        "schema": "orchestrator_dialogue_v1",
        "live_lap": lap,
        "driver_session_uid": getattr(facts, "session_uid", None) if facts else None,
        "last_referent": dlg.last_referent,
        "referenced_rival": _rival_summary(facts, dlg.last_referent),
        "current_strategy_plan": _strategy_plan(facts),
        "tyres_snapshot_labels_only": _tyres_summary(facts),
        "scenario_under_discussion": _detect_scenario(question, dlg),
        "last_topic": dlg.recent_spoken[-1].topic if dlg.recent_spoken else None,
        "conversation_history": _history_entries(dlg, current_lap=lap),
        "rules": [
            "Understand Italian and English; reply in English.",
            "History is for referents and topic only — never reuse live numbers from history.",
            "Fresh figures require a tool call in this turn.",
            "Distinguish operational Phase 5 calls from what-if or prediction tool output.",
        ],
    }
    return ctx


def format_structured_context_for_prompt(ctx: dict[str, Any]) -> str:
    """Compact JSON string embedded in the system prompt."""
    return json.dumps(ctx, ensure_ascii=True, sort_keys=True, default=str)


__all__ = [
    "build_structured_dialogue_context",
    "format_structured_context_for_prompt",
]