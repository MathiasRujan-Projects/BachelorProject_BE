"""Driver-declared pit/compound intent -> plan_for_pit (read-only; Phase 5 stays authoritative)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.request_slots import answer_language, detect_radio_language
from telemetry.engineer_v2.tools_registry import ToolSession, invoke_tool
from telemetry.strategy_sim import plan_text
from telemetry.voice_talkback.fast_path import clamp_spoken
from telemetry.voice_talkback.query import Answer
from telemetry.voice_talkback.understand import Understanding

# Per-session driver intent (keyed by session_uid; cleared after a real stop).
_STORE: dict[str, dict[str, Any]] = {}

_RAW_CODE = re.compile(
    r"\b(pit_lap_not_in_future|no_legal_plan_at_pit_lap|no_feasible_plan|pit_lap_after_finish)\b",
    re.I,
)


@dataclass
class DriverIntentRecord:
    session_uid: str
    pit_lap: int
    compound: Optional[str] = None
    recorded_at_lap: Optional[int] = None
    plan_snapshot: dict[str, Any] = field(default_factory=dict)
    trace_module: str = "block4_driver_intent_v1"


def record_two_stop_driver_intent(
    session_uid: Any,
    *,
    facts: Mapping[str, Any],
    question: str,
    compound: Optional[str],
    language: str,
) -> dict[str, Any]:
    cand = facts.get("candidate") if isinstance(facts.get("candidate"), dict) else {}
    laps = [int(lap) for lap in (cand.get("pit_laps") or []) if lap is not None]
    return record_driver_intent(
        session_uid,
        {
            "two_stop": True,
            "pit_laps": laps,
            "pit_lap": laps[0] if laps else None,
            "compound": compound,
            "counterfactual": dict(facts),
            "question": question,
            "language": language,
        },
    )


def record_driver_intent(session_uid: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    record = {
        **dict(payload),
        "trace_module": "block4_driver_intent_v1",
        "session_uid": str(session_uid),
    }
    _STORE[str(session_uid)] = record
    return record


def latest_driver_intent(session_uid: Any) -> Optional[dict[str, Any]]:
    return _STORE.get(str(session_uid or ""))


def clear_driver_intent(session_uid: Any) -> None:
    _STORE.pop(str(session_uid or ""), None)


def driver_intent_wanted_compound(session_uid: Any) -> Optional[str]:
    row = latest_driver_intent(session_uid)
    if not row:
        return None
    pf = row.get("plan_for_pit") if isinstance(row.get("plan_for_pit"), dict) else {}
    return (
        pf.get("recommended_compound_name")
        or pf.get("requested_compound_name")
        or row.get("compound")
    )


def _live_lap(ctx: Any) -> int:
    return int(getattr(ctx, "live_lap", None) or getattr(ctx, "completed_lap", None) or 0)


def _next_pit_boundary(ctx: Any) -> int:
  lap = _live_lap(ctx)
  return max(1, lap + 1)


def _pit_lap_from_understanding(ctx: Any, u: Understanding, question: str) -> int:
    folded = question.lower()
    if u.pit_now or re.search(r"\b(coming in|i'm coming in|entro|rientro|box now|mi fermo ora)\b", folded):
        return _next_pit_boundary(ctx)
    if u.lap is not None:
        return int(u.lap)
    if re.search(r"\bnext lap\b|\bprossimo giro\b", folded):
        return _next_pit_boundary(ctx)
    return _next_pit_boundary(ctx)


def _brief(ctx: Any) -> dict:
    snap = getattr(ctx, "brief_snapshot", None)
    if isinstance(snap, dict) and snap:
        return dict(snap)
    brief = getattr(ctx, "brief", None)
    return dict(brief) if isinstance(brief, dict) else {}


def _rest_plan_phrase(result: Mapping[str, Any], *, italian: bool) -> str:
    plan = result.get("plan")
    if not isinstance(plan, dict):
        alt = result.get("best_alternative_plan")
        plan = alt if isinstance(alt, dict) else None
    if not plan:
        return "Poi fino alla fine" if italian else "Then to the end"
    stops = plan.get("stops") or []
    if len(stops) <= 1:
        return "Poi fino alla fine" if italian else "Then to the end"
    tail = stops[1:]
    bits = []
    for stop in tail:
        lap = stop.get("lap")
        cname = stop.get("compound_name") or stop.get("compound")
        if lap is None or not cname:
            continue
        if italian:
            bits.append(f"poi {cname} giro {lap}")
        else:
            bits.append(f"then {cname} lap {lap}")
    if not bits:
        return "Poi fino alla fine" if italian else "Then to the end"
    return ", ".join(bits)


def _max_stint_wear_pct(plan: Optional[Mapping[str, Any]]) -> Optional[float]:
    if not isinstance(plan, dict):
        return None
    wears = plan.get("stint_wear_end_pct")
    if wears is None:
        wears = plan.get("stint_wear_end") or []
    nums = [float(w) for w in wears if w is not None]
    return max(nums) if nums else None


def _spoken_sentences(parts: list[str]) -> str:
    out: list[str] = []
    for raw in parts:
        text = " ".join(str(raw or "").split())
        if not text:
            continue
        if text[-1] not in ".!?":
            text += "."
        out.append(text)
    return " ".join(out)


def _human_failure(result: Mapping[str, Any], *, italian: bool) -> str:
    reason = str(result.get("reason") or "")
    if reason == "pit_lap_not_in_future":
        return (
            "Quella fermata e' gia' passata; dimmi un giro futuro."
            if italian
            else "That stop lap is in the past; give me a future lap."
        )
    if reason == "pit_lap_after_finish":
        return "Dopo il traguardo non si puo'." if italian else "That's after the finish."
    expl = str(result.get("explanation") or "").strip()
    if expl and not _RAW_CODE.search(expl):
        return expl
    return "Non riesco a pianificare quella fermata." if italian else "Can't plan that stop right now."


def _compound_label(spoken: Optional[str]) -> Optional[str]:
    if not spoken:
        return None
    text = spoken.replace(" tyres", "").replace("tyres", "").replace("tyre", "").strip()
    if not text:
        return None
    return text[:1].upper() + text[1:]


def _compound_refusal_subject(label: str) -> str:
    if label.lower() in ("soft", "medium", "hard", "inter", "wet"):
        return f"{label}s"
    return label


def _alt_wear_pct(result: Mapping[str, Any], *, refused: bool = False) -> Optional[float]:
    if refused:
        alt_wear = _max_stint_wear_pct(result.get("best_alternative_plan"))
        if alt_wear is not None:
            return alt_wear
    wear = result.get("wear_projection_end_pct")
    if wear is not None:
        return float(wear)
    alt_wear = _max_stint_wear_pct(result.get("best_alternative_plan"))
    if alt_wear is not None:
        return alt_wear
    return _max_stint_wear_pct(result.get("plan") if isinstance(result.get("plan"), dict) else None)


def answer_driver_intent(ctx: Any, question: str, understood: Understanding) -> Answer:
    intent = understood.intent
    italian = answer_language(question) == "it"
    pit_lap = _pit_lap_from_understanding(ctx, understood, question)
    if intent == "TYRE_CHOICE_NOW":
        pit_lap = _next_pit_boundary(ctx)
    compound = understood.compound
    session_uid = str(getattr(ctx, "session_uid", "") or "0")
    session = ToolSession(
        snapshot=dict(getattr(ctx, "telemetry_snapshot", {}) or {}),
        brief=_brief(ctx),
        shadow=getattr(ctx, "shadow_rejoin", None),
        question=question,
    )
    if understood.two_stop:
        from telemetry.voice_talkback.counterfactual import speak_two_stop

        first_lap = int(understood.lap) if understood.lap is not None else None
        text, facts = speak_two_stop(
            session.race_context(),
            first_lap=first_lap,
            compound=compound,
        )
        trace_record = record_two_stop_driver_intent(
            session_uid,
            facts=facts,
            question=question,
            compound=compound,
            language="it" if italian else "en",
        )
        return Answer(
            clamp_spoken(text),
            intent,
            ["evaluate_stop_counterfactual", "counterfactual"],
            "informational",
            details={"counterfactual": facts, "driver_intent_trace": trace_record, "two_stop": True},
        )
    args: dict[str, Any] = {"pit_lap": pit_lap}
    if compound:
        args["compound"] = compound.replace(" tyres", "").replace("tyres", "").strip()
    report, latency_ms = invoke_tool("plan_for_pit", session, args)
    result = report.result if isinstance(report.result, dict) else {}
    trace_record = record_driver_intent(
        session_uid,
        {
            "pit_lap": pit_lap,
            "compound": compound,
            "tool_latency_ms": latency_ms,
            "plan_for_pit": result,
            "question": question,
            "language": "it" if italian else "en",
        },
    )
    if not report.available or not result.get("available"):
        text = clamp_spoken(_human_failure(result, italian=italian))
        return Answer(
            text,
            intent,
            ["plan_for_pit"],
            "unavailable",
            details={**result, "driver_intent_trace": trace_record},
        )
    legal = result.get("legal")
    phase5_compound = None
    strat = _brief(ctx).get("strategy") if isinstance(_brief(ctx).get("strategy"), dict) else {}
    stops = strat.get("stops") if isinstance(strat.get("stops"), list) else []
    if stops and isinstance(stops[0], dict):
        phase5_compound = stops[0].get("compound_name") or strat.get("recommended_compound")
    rec = phase5_compound or result.get("recommended_compound_name") or result.get("recommended_compound")
    if compound is None and phase5_compound:
        rec = phase5_compound
    req_name = result.get("requested_compound_name") or _compound_label(compound)
    if not req_name and compound:
        req_name = _compound_label(compound)
    delta_s = result.get("delta_vs_baseline_s")
    if delta_s is None and result.get("delta_vs_baseline_ms") is not None:
        delta_s = float(result["delta_vs_baseline_ms"]) / 1000.0
    refused_compound = bool(compound and legal is False)
    wear = _alt_wear_pct(result, refused=refused_compound)
    rest = _rest_plan_phrase(result, italian=italian)
    parts: list[str] = []
    if italian:
        parts.append(f"Fermata giro {pit_lap}.")
    else:
        parts.append(f"Stop lap {pit_lap}.")
    if compound and legal is False:
        alt = result.get("best_alternative_compound_name") or rec
        alt_delta_ms = result.get("best_alternative_delta_ms")
        d_s = float(alt_delta_ms) / 1000.0 if alt_delta_ms is not None else delta_s
        reason = str(result.get("explanation") or "not legal here").split(" Best alternative")[0].strip()
        reason = re.sub(r"\s+", " ", reason).rstrip(".")
        label = _compound_label(compound) or str(compound)
        if italian:
            parts.append(f"{label} non va: {reason}. Meglio {alt}, {d_s:+.1f} s.")
        else:
            subject = _compound_refusal_subject(label)
            parts.append(f"{subject} don't work here: {reason}. Best is {alt}, {d_s:+.1f} s.")
    elif legal and req_name and compound:
        if italian:
            parts.append(f"Confermo {_compound_label(req_name)}.")
        else:
            parts.append(f"Confirmed {_compound_label(req_name)}.")
    elif rec:
        if italian:
            parts.append(f"Gomma migliore {rec}.")
        else:
            parts.append(f"Best tyre {rec}.")
    if delta_s is not None and (compound is None or legal is not False):
        if abs(float(delta_s)) < 0.05:
            parts.append(
                "Verso piano attuale, circa uguale."
                if italian
                else "Versus current plan, about the same as the current plan."
            )
        else:
            sign = "gain" if float(delta_s) < 0 else "cost"
            if italian:
                parts.append(f"Verso piano attuale, {abs(float(delta_s)):.1f} s di {sign}.")
            else:
                parts.append(f"Versus current plan, {abs(float(delta_s)):.1f} s {sign}.")
    elif compound is None or legal is not False:
        parts.append("Versus current plan, delta unknown." if not italian else "Verso piano attuale, delta sconosciuto.")
    parts.append(rest)
    if wear is not None and float(wear) >= 1.0:
        if italian:
            parts.append(f"Usura fine stint ~{float(wear):.0f}%.")
        else:
            parts.append(f"Projected stint end wear {float(wear):.0f}%.")
    spoken_plan = plan_text(result.get("plan")) if isinstance(result.get("plan"), dict) else None
    text = clamp_spoken(_spoken_sentences(parts))
    return Answer(
        text,
        intent,
        ["plan_for_pit", "phase5_sim"],
        "informational",
        details={
            **result,
            "driver_intent": True,
            "pit_lap": pit_lap,
            "driver_intent_trace": trace_record,
            "plan_spoken": spoken_plan,
        },
    )