"""§5 gates for grounded undercut/overcut advisory speech (not a pit call)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.conversation import guard_phase5_text
from telemetry.engineer_v2.model_facts import _UNDERCUT_KEYS
from telemetry.engineer_v2.tool_orchestrator import tool_results_grounded
from telemetry.engineer_v2.trace import new_trace_id, utc_now_iso, validate_trace_record

_STRATEGY_RECOMMENDATIONS = _UNDERCUT_KEYS
_HIGH_TRAFFIC = frozenset({"close_group", "pit_train", "close_traffic", "slower_traffic"})
_PLAN_LAP_RE = re.compile(r"\blap\s*(\d+)\b", re.IGNORECASE)
_NO_STOP_RE = re.compile(r"\bno\s+stop\b", re.IGNORECASE)


def _row(rows: Sequence[Mapping[str, Any]], name: str) -> Mapping[str, Any]:
    for row in rows:
        if str(row.get("name") or "") == name:
            return row
    return {}


def _row_result(row: Mapping[str, Any]) -> Mapping[str, Any]:
    block = row.get("result")
    return block if isinstance(block, Mapping) else {}


def _row_basis(row: Mapping[str, Any]) -> Mapping[str, Any]:
    block = row.get("basis")
    return block if isinstance(block, Mapping) else {}


def _row_available(row: Mapping[str, Any]) -> bool:
    return row.get("available") is True and not row.get("error")


def _is_sim_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _fresh_row(row: Mapping[str, Any]) -> bool:
    return _row_basis(row).get("decision_fresh") is True


def _parse_stop_list(plan: Any) -> Optional[list[int]]:
    if plan is None:
        return None
    text = str(plan).strip()
    if not text:
        return None
    if _NO_STOP_RE.search(text):
        return []
    laps = [int(match.group(1)) for match in _PLAN_LAP_RE.finditer(text)]
    if not laps:
        return None
    return laps


def _direction_from_stop_lists(
    mode: str,
    *,
    plan_laps: list[int],
    alt_laps: list[int],
) -> Optional[bool]:
    if not plan_laps or not alt_laps:
        return None
    min_len = min(len(plan_laps), len(alt_laps))
    first_diff: Optional[int] = None
    for index in range(min_len):
        if plan_laps[index] != alt_laps[index]:
            first_diff = index
            break
    if first_diff is None:
        if len(plan_laps) != len(alt_laps):
            return None
        return False
    plan_lap = plan_laps[first_diff]
    alt_lap = alt_laps[first_diff]
    if alt_lap < plan_lap:
        return mode == "undercut"
    if alt_lap > plan_lap:
        return mode == "overcut"
    return False


def _alternative_mode_match(
    mode: str,
    *,
    plan: Any,
    alternative: Any,
) -> Optional[bool]:
    """True when pit timing supports ``mode``; False when it contradicts; None if unknown."""
    plan_laps = _parse_stop_list(plan)
    alt_laps = _parse_stop_list(alternative)
    if plan_laps is None or alt_laps is None:
        return None
    return _direction_from_stop_lists(mode, plan_laps=plan_laps, alt_laps=alt_laps)


def _counterfactual_mode_match(mode: str, result: Mapping[str, Any]) -> Optional[bool]:
    try:
        baseline = int(result.get("baseline_lap"))
        requested = int(result.get("requested_lap"))
    except (TypeError, ValueError):
        return None
    if requested < baseline:
        return mode == "undercut"
    if requested > baseline:
        return mode == "overcut"
    return False


def sim_seconds_from_rows(
    tool_rows: Sequence[Mapping[str, Any]],
    *,
    overcut: bool = False,
) -> tuple[Optional[float], str]:
    """Published simulator margin gated on tool availability and plan match.

    ``evaluate_proposal`` publishes ``status='evaluated'`` with ``delta_s`` on
    success. ``status='conditional'`` is rejected here: the §5 undercut line does
    not state the safety-car stop-cost caveat (see ``speak_proposal``).
    """
    mode = "overcut" if overcut else "undercut"
    alt_row = _row(tool_rows, "strategy_alternatives")
    if _row_available(alt_row) and _fresh_row(alt_row):
        result = _row_result(alt_row)
        direction = _alternative_mode_match(
            mode,
            plan=result.get("plan"),
            alternative=result.get("alternative"),
        )
        if direction is False:
            return None, "direction_mismatch"
        if direction is None:
            return None, "direction_unknown"
        loss = result.get("alternative_loss_s")
        if _is_sim_number(loss):
            return float(loss), "strategy_alternatives"
        return None, "sim_figure_missing"

    stop_row = _row(tool_rows, "evaluate_stop_counterfactual")
    if _row_available(stop_row) and _fresh_row(stop_row):
        result = _row_result(stop_row)
        status = str(result.get("status") or "")
        cf_dir = _counterfactual_mode_match(mode, result)
        if cf_dir is False:
            return None, "direction_mismatch"
        if cf_dir is None:
            return None, "direction_unknown"
        if status == "evaluated" and cf_dir is True:
            delta = result.get("delta_s")
            if _is_sim_number(delta):
                return float(delta), "evaluate_stop_counterfactual"
        if status == "conditional":
            return None, "counterfactual_status"
        if status and status not in ("evaluated", "conditional"):
            return None, "counterfactual_status"
    return None, "sim_figure_missing"


def traffic_high_from_shadow(shadow_result: Mapping[str, Any]) -> bool:
    kinds: list[str] = []
    rejoin = shadow_result.get("rejoin")
    if isinstance(rejoin, Mapping) and rejoin.get("traffic_risk"):
        kinds.append(str(rejoin.get("traffic_risk")))
    block = shadow_result.get("undercut_overcut")
    if isinstance(block, Mapping):
        for candidate in block.get("candidate_traffic_risks") or []:
            kinds.append(str(candidate))
        if block.get("traffic_high") is True:
            return True
    return any(kind in _HIGH_TRAFFIC for kind in kinds)


def _phase5_phrase(facts: RaceFacts) -> str:
    action = str(facts.action or "").strip()
    if action == "STAY_OUT":
        return "stay out"
    if action == "BOX":
        return "box"
    return action.lower().replace("_", " ") if action else "unchanged"


@dataclass(frozen=True)
class UndercutSpeechVerdict:
    speakable: bool
    reason: str
    recommendation: Optional[str] = None
    sim_loss_s: Optional[float] = None
    sim_source: Optional[str] = None
    traffic_high: bool = False
    shadow_state: Optional[str] = None


@dataclass
class UndercutDraftResult:
    text: str
    guarded_text: str
    phase5_guard: str
    grounding_ok: bool
    trace_record: dict[str, Any] = field(default_factory=dict)


def undercut_speakable(
    tool_rows: Sequence[Mapping[str, Any]],
    *,
    overcut: bool = False,
) -> UndercutSpeechVerdict:
    shadow_row = _row(tool_rows, "shadow_strategy_evidence")
    if not _row_available(shadow_row):
        return UndercutSpeechVerdict(False, "shadow_unavailable")
    shadow = _row_result(shadow_row)
    state = str(shadow.get("shadow_state") or "")
    if state != "ok":
        return UndercutSpeechVerdict(False, f"shadow_{state or 'unavailable'}", shadow_state=state)
    recommendation = str(shadow.get("recommendation") or "")
    if recommendation not in _STRATEGY_RECOMMENDATIONS:
        return UndercutSpeechVerdict(False, "recommendation_missing", shadow_state=state)
    wanted = "overcut_opportunity" if overcut else "undercut_opportunity"
    if recommendation != wanted:
        return UndercutSpeechVerdict(
            False,
            "recommendation_mismatch",
            recommendation=recommendation,
            shadow_state=state,
        )
    sim, source = sim_seconds_from_rows(tool_rows, overcut=overcut)
    if sim is None:
        return UndercutSpeechVerdict(False, source, recommendation=recommendation, shadow_state=state)
    traffic = traffic_high_from_shadow(shadow)
    return UndercutSpeechVerdict(
        True,
        "ok",
        recommendation=recommendation,
        sim_loss_s=sim,
        sim_source=source,
        traffic_high=traffic,
        shadow_state=state,
    )


def _uncertainty_note(traffic_high: bool) -> str:
    if traffic_high:
        return "traffic not costed; no validated uncertainty"
    return "no validated uncertainty band"


def build_undercut_trace_record(
    *,
    spoken_text: str,
    tool_rows: Sequence[Mapping[str, Any]],
    facts: RaceFacts,
    verdict: UndercutSpeechVerdict,
    guards: Mapping[str, Any],
    driver_text: str = "",
    session_uid: Optional[str] = None,
    lap: Optional[int] = None,
) -> dict[str, Any]:
    models_used = [{"name": "phase8_shadow", "version": "shadow_file"}]
    if verdict.sim_source == "strategy_alternatives":
        models_used.append({"name": "phase5_sim", "version": "alternative_loss_s"})
    elif verdict.sim_source == "evaluate_stop_counterfactual":
        models_used.append({"name": "phase5_sim", "version": "counterfactual_delta_s"})
    uncertainty = _uncertainty_note(verdict.traffic_high)
    return {
        "trace_id": new_trace_id(),
        "timestamp_utc": utc_now_iso(),
        "session_uid": session_uid,
        "lap": lap,
        "kind": "driver_turn",
        "trigger": {
            "driver_text": driver_text,
            "intent": "UNKNOWN",
            "detector_id": None,
            "source": "voice",
        },
        "telemetry_inputs": [
            {
                "field": "action",
                "value": facts.action,
                "source": "phase5",
                "fresh": facts.decision_fresh,
                "age_s": None,
            }
        ]
        if facts.action
        else [],
        "tools_called": [dict(row) for row in tool_rows],
        "models_used": models_used,
        "predicted_outcomes": [
            {
                "option": "overcut_advisory" if verdict.recommendation == "overcut_opportunity" else "undercut_advisory",
                "delta_race_time_s": verdict.sim_loss_s,
                "confidence": "low",
                "uncertainty_note": uncertainty,
            }
        ]
        if verdict.sim_loss_s is not None
        else [],
        "phase5_action": {
            "action": facts.action,
            "decision_fresh": facts.decision_fresh,
            "target_lap": facts.target_lap,
        },
        "evidence": [
            f"shadow:{verdict.recommendation}",
            (
                f"sim:alternative_loss_s={verdict.sim_loss_s}"
                if verdict.sim_source == "strategy_alternatives"
                else f"sim:counterfactual_delta_s={verdict.sim_loss_s}"
            ),
            f"phase5:{facts.action}",
        ],
        "spoken_text": spoken_text,
        "guards": dict(guards),
        "llm_calls": [],
        "latencies": {
            "stt_ms": None,
            "ack_ms": None,
            "tts_ms": None,
            "speech_end_to_audio_ms": None,
            "orchestration_ms": None,
        },
        # Driver-turn rows keep ``candidates`` empty per ORCHESTRATOR_P6_DESIGN §4.1.1 / §4.2.
        "candidates": [],
        "fallback_reason": None if verdict.speakable else verdict.reason,
    }


def draft_undercut_line(
    verdict: UndercutSpeechVerdict,
    facts: RaceFacts,
    tool_rows: Sequence[Mapping[str, Any]],
    *,
    overcut: bool = False,
    driver_text: str = "",
    session_uid: Optional[str] = None,
    lap: Optional[int] = None,
) -> Optional[UndercutDraftResult]:
    if not verdict.speakable or verdict.sim_loss_s is None:
        return None
    name = "Overcut" if overcut else "Undercut"
    loss = verdict.sim_loss_s
    uncertainty = "Traffic not costed." if verdict.traffic_high else "No validated uncertainty band."
    if facts.decision_fresh and facts.action:
        call = _phase5_phrase(facts)
        phase5_clause = f"Current call: {call}."
    else:
        phase5_clause = "The strategy brief is not current."
    draft = f"{name} shows about {loss:g} seconds on the sim. {phase5_clause} This is a shadow estimate. {uncertainty}"
    guarded = guard_phase5_text(draft, facts)
    phase5_guard = "allowed" if guarded == draft else "held"
    grounding_ok = guarded == draft and tool_results_grounded(
        guarded, tool_rows, facts=facts.public()
    )
    guards = {
        "phase5_text": phase5_guard,
        "phase5_quote": "n/a",
        "grounding": "passed" if grounding_ok else "rejected",
        "reason": None if grounding_ok else "grounding_or_phase5",
    }
    spoken = guarded if grounding_ok else ""
    trace = build_undercut_trace_record(
        spoken_text=spoken or draft,
        tool_rows=tool_rows,
        facts=facts,
        verdict=verdict,
        guards=guards,
        driver_text=driver_text,
        session_uid=session_uid,
        lap=lap,
    )
    if validate_trace_record(trace):
        return None
    return UndercutDraftResult(
        text=spoken,
        guarded_text=guarded,
        phase5_guard=phase5_guard,
        grounding_ok=grounding_ok,
        trace_record=trace,
    )


__all__ = [
    "UndercutDraftResult",
    "UndercutSpeechVerdict",
    "build_undercut_trace_record",
    "draft_undercut_line",
    "sim_seconds_from_rows",
    "traffic_high_from_shadow",
    "undercut_speakable",
]