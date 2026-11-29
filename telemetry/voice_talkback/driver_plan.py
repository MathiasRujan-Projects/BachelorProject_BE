"""Driver-declared strategy plan: evaluated by Phase 5, shown on the brief overlay."""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from telemetry.driver_tyre_speech import driver_plan_text
from telemetry.strategy_sim import plan_text
from telemetry.voice_talkback.driver_intent import (
    answer_driver_intent,
    clear_driver_intent,
    latest_driver_intent,
    record_driver_intent,
)
from telemetry.voice_talkback.query import Answer
from telemetry.voice_talkback.understand import Understanding

_STORE: dict[str, dict[str, Any]] = {}


def _brief_strategy(ctx: Any) -> dict[str, Any]:
    snap = getattr(ctx, "brief_snapshot", None)
    if isinstance(snap, dict) and snap:
        brief = dict(snap)
    else:
        brief = getattr(ctx, "brief", None)
        brief = dict(brief) if isinstance(brief, dict) else {}
    return dict(brief.get("strategy") or {})


def record_active_driver_plan(session_uid: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    row = {
        **dict(payload),
        "trace_module": "build22_driver_plan_v1",
        "session_uid": str(session_uid),
    }
    _STORE[str(session_uid)] = row
    return row


def latest_driver_plan(session_uid: Any) -> Optional[dict[str, Any]]:
    return _STORE.get(str(session_uid or ""))


def clear_driver_plan(session_uid: Any) -> None:
    _STORE.pop(str(session_uid or ""), None)


def _spoken_plan_from_pending(row: Mapping[str, Any], strategy: dict[str, Any]) -> Optional[str]:
    spoken = row.get("plan_spoken") or row.get("plan_text")
    if isinstance(spoken, str) and spoken.strip():
        return spoken.strip()
    pf = row.get("plan_for_pit")
    if isinstance(pf, dict) and isinstance(pf.get("plan"), dict):
        basis = strategy.get("cost_basis") if isinstance(strategy.get("cost_basis"), dict) else {}
        return driver_plan_text(pf["plan"], labels=basis.get("tyre_labels"), strategy=strategy) or plan_text(
            pf["plan"]
        )
    pit_laps = row.get("pit_laps") if isinstance(row.get("pit_laps"), list) else []
    if pit_laps:
        basis = strategy.get("cost_basis") if isinstance(strategy.get("cost_basis"), dict) else {}
        labels = basis.get("tyre_labels") if isinstance(basis.get("tyre_labels"), dict) else {}
        rec = strategy.get("recommended_tyre") or strategy.get("recommended_compound")
        stops = []
        for lap in pit_laps:
            stop: dict[str, Any] = {"lap": int(lap)}
            if rec:
                stop["compound_name"] = rec
            stops.append(stop)
        plan = {"stops": stops}
        return driver_plan_text(plan, labels=labels, strategy=strategy) or ", ".join(
            f"lap {int(lap)}" for lap in pit_laps
        )
    return None


def apply_plan_overlay(brief: dict[str, Any], session_uid: Any) -> dict[str, Any]:
    """Read-only dashboard overlay; does not change Phase 5 BOX/STAY OUT."""
    row = latest_driver_plan(session_uid)
    if not row:
        return brief
    out = dict(brief)
    strategy = dict(out.get("strategy") or {})
    text = _spoken_plan_from_pending(row, strategy)
    if text:
        strategy = {**strategy, "driver_plan_overlay": text, "plan": text, "driver_plan": text}
    pit_laps = row.get("pit_laps") if isinstance(row.get("pit_laps"), list) else []
    if pit_laps:
        strategy = {
            **strategy,
            "stops": [{"lap": int(lap)} for lap in pit_laps],
        }
    out["strategy"] = strategy
    return out


def persist_confirmed_counter_proposal(session_uid: Any, record: Mapping[str, Any]) -> dict[str, Any]:
    """Promote a confirmed counter-proposal into the live brief overlay."""
    from telemetry.race_brief import read_brief, write_brief
    from telemetry.voice_talkback.driver_intent import record_two_stop_driver_intent

    uid = str(session_uid or "")
    counterfactual = record.get("counterfactual") if isinstance(record.get("counterfactual"), dict) else {}
    two_stop = bool(record.get("two_stop"))
    pit_laps = [int(lap) for lap in (record.get("pit_laps") or []) if lap is not None]
    if not pit_laps:
        cand = counterfactual.get("candidate") if isinstance(counterfactual.get("candidate"), dict) else {}
        pit_laps = [int(lap) for lap in (cand.get("pit_laps") or []) if lap is not None]
    if two_stop and counterfactual:
        record_two_stop_driver_intent(
            uid,
            facts=counterfactual,
            question=str(record.get("driver_text") or ""),
            compound=record.get("compound"),
            language="en",
        )
    brief = read_brief(session_uid=uid)
    strategy = dict(brief.get("strategy") or {})
    spoken = _spoken_plan_from_pending(
        {
            **dict(record),
            "plan_spoken": None,
            "pit_laps": pit_laps,
        },
        strategy,
    )
    active = record_active_driver_plan(
        uid,
        {
            "two_stop": two_stop,
            "pit_laps": pit_laps,
            "plan_spoken": spoken,
            "counterfactual": counterfactual,
            "confirmed": True,
            "confirmation_text": record.get("confirmation_text"),
        },
    )
    updated = apply_plan_overlay({**brief, "session_uid": brief.get("session_uid") or uid}, uid)
    write_brief(updated)
    return active


def answer_driver_plan_change(ctx: Any, question: str, understood: Understanding) -> Answer:
    """box on lap N / two stops / back to model plan."""
    intent = understood.intent
    session_uid = str(getattr(ctx, "session_uid", "") or "0")
    folded = question.lower()
    if intent == "DRIVER_PLAN_REVERT":
        clear_driver_plan(session_uid)
        clear_driver_intent(session_uid)
        return Answer(
            "Back on the model plan.",
            intent,
            ["phase5"],
            "informational",
        )
    if re.search(r"\btwo[- ]stops?\b", folded) and not understood.lap:
        understood = Understanding(
            "DRIVER_PIT_INTENT",
            two_stop=True,
            compound=understood.compound,
            lap=understood.lap,
        )
    ans = answer_driver_intent(ctx, question, understood)
    trace = {}
    if isinstance(ans.details, dict):
        trace = ans.details.get("driver_intent_trace") or {}
    pf = ans.details.get("plan_for_pit") if isinstance(ans.details, dict) else {}
    if not isinstance(pf, dict):
        pf = {}
    spoken = ans.details.get("plan_spoken") if isinstance(ans.details, dict) else None
    if not spoken and isinstance(pf.get("plan"), dict):
        strategy = _brief_strategy(ctx)
        basis = strategy.get("cost_basis") if isinstance(strategy.get("cost_basis"), dict) else {}
        spoken = driver_plan_text(pf["plan"], labels=basis.get("tyre_labels"), strategy=strategy) or plan_text(pf["plan"])
    active = record_active_driver_plan(
        session_uid,
        {
            "question": question,
            "plan_for_pit": pf,
            "plan_spoken": spoken,
            "trace": trace,
        },
    )
    details = dict(ans.details or {})
    details["driver_plan_trace"] = active
    return Answer(ans.text, intent, list(ans.sources), ans.authority, details=details)