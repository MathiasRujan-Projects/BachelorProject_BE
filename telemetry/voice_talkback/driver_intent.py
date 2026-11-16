"""Driver-declared pit/compound intent -> plan_for_pit (read-only; Phase 5 stays authoritative)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.tools_registry import ToolSession, invoke_tool
from telemetry.voice_talkback.fast_path import clamp_spoken
from telemetry.voice_talkback.query import Answer
from telemetry.voice_talkback.understand import Understanding

_STORE: dict[str, dict[str, Any]] = {}


@dataclass
class DriverIntentRecord:
    session_uid: str
    pit_lap: int
    compound: Optional[str] = None
    recorded_at_lap: Optional[int] = None
    plan_snapshot: dict[str, Any] = field(default_factory=dict)
    trace_module: str = "block4_driver_intent_v1"


def record_driver_intent(session_uid: str, payload: Mapping[str, Any]) -> None:
    _STORE[str(session_uid)] = dict(payload)


def latest_driver_intent(session_uid: Any) -> Optional[dict[str, Any]]:
    return _STORE.get(str(session_uid or ""))


def _live_lap(ctx: Any) -> int:
    return int(getattr(ctx, "live_lap", None) or getattr(ctx, "completed_lap", None) or 0)


def _pit_lap_from_understanding(ctx: Any, u: Understanding, question: str) -> int:
    folded = question.lower()
    if u.pit_now or re.search(r"\b(coming in|box now|mi fermo)\b", folded):
        return _live_lap(ctx)
    if u.lap is not None:
        return int(u.lap)
    if re.search(r"\bnext lap\b|\bprossimo giro\b", folded):
        return _live_lap(ctx) + 1
    return _live_lap(ctx) + 1


def _brief(ctx: Any) -> dict:
    snap = getattr(ctx, "brief_snapshot", None)
    if isinstance(snap, dict) and snap:
        return dict(snap)
    brief = getattr(ctx, "brief", None)
    return dict(brief) if isinstance(brief, dict) else {}


def answer_driver_intent(ctx: Any, question: str, understood: Understanding) -> Answer:
    intent = understood.intent
    pit_lap = _pit_lap_from_understanding(ctx, understood, question)
    if intent == "TYRE_CHOICE_NOW":
        pit_lap = _live_lap(ctx)
    compound = understood.compound
    session = ToolSession(
        snapshot=dict(getattr(ctx, "telemetry_snapshot", {}) or {}),
        brief=_brief(ctx),
        shadow=getattr(ctx, "shadow_rejoin", None),
        question=question,
    )
    args: dict[str, Any] = {"pit_lap": pit_lap}
    if compound:
        args["compound"] = compound.replace(" tyres", "").replace("tyres", "").strip()
    report, latency_ms = invoke_tool("plan_for_pit", session, args)
    result = report.result if isinstance(report.result, dict) else {}
    record_driver_intent(
        str(getattr(ctx, "session_uid", "") or "0"),
        {
            "pit_lap": pit_lap,
            "compound": compound,
            "tool_latency_ms": latency_ms,
            "plan_for_pit": result,
            "question": question,
        },
    )
    if not report.available:
        text = clamp_spoken(str(report.error or result.get("explanation") or "Can't plan that stop right now."))
        return Answer(text, intent, ["plan_for_pit"], "unavailable", details=result)
    requested = result.get("requested_compound_name") or result.get("requested_compound")
    legal = result.get("legal")
    rec = result.get("recommended_compound_name") or result.get("recommended_compound")
    delta_s = result.get("delta_vs_baseline_s")
    wear = result.get("wear_projection_end_pct")
    parts = [f"Stop lap {pit_lap}."]
    if compound and legal is False:
        parts.append(f"{compound} isn't legal. Best alternative {rec}.")
    elif rec:
        parts.append(f"Best tyre {rec}.")
    if delta_s is not None:
        sign = "gain" if float(delta_s) < 0 else "cost"
        parts.append(f"Versus current plan, about {abs(float(delta_s)):.1f}s {sign}.")
    if wear is not None:
        parts.append(f"Projected stint end wear {float(wear):.0f}%.")
    if requested and legal:
        parts.append(f"Confirmed {requested}.")
    text = clamp_spoken(" ".join(parts))
    return Answer(
        text,
        intent,
        ["plan_for_pit", "phase5_sim"],
        "informational",
        details={**result, "driver_intent": True, "pit_lap": pit_lap},
    )