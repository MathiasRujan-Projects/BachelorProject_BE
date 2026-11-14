"""§5 gates for grounded undercut/overcut advisory speech (not a pit call)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

from telemetry.engineer_v2.model_facts import _UNDERCUT_KEYS

_STRATEGY_RECOMMENDATIONS = _UNDERCUT_KEYS
_NOT_A_PIT = "NOT_A_PIT_CALL"


def _row_result(rows: Sequence[Mapping[str, Any]], name: str) -> Mapping[str, Any]:
    for row in rows:
        if str(row.get("name") or "") == name:
            block = row.get("result")
            if isinstance(block, Mapping):
                return block
    return {}


def sim_seconds_from_rows(rows: Sequence[Mapping[str, Any]]) -> Optional[float]:
    """Published simulator margin: strategy alternative or counterfactual delta."""
    alt = _row_result(rows, "strategy_alternatives")
    loss = alt.get("alternative_loss_s")
    if isinstance(loss, (int, float)):
        return float(loss)
    stop = _row_result(rows, "evaluate_stop_counterfactual")
    delta = stop.get("delta_s")
    if isinstance(delta, (int, float)):
        return float(delta)
    return None


def _traffic_high(shadow_row: Mapping[str, Any]) -> bool:
    block = shadow_row.get("undercut_overcut")
    if isinstance(block, Mapping) and block.get("traffic_high"):
        return True
    rejoin = shadow_row.get("rejoin")
    if isinstance(rejoin, Mapping):
        risk = str(rejoin.get("traffic_risk") or "")
        return risk in {"pit_train", "high", "marginal"}
    return False


@dataclass(frozen=True)
class UndercutSpeechVerdict:
    speakable: bool
    reason: str
    recommendation: Optional[str] = None
    sim_loss_s: Optional[float] = None
    traffic_high: bool = False
    shadow_state: Optional[str] = None


def undercut_speakable(
    tool_rows: Sequence[Mapping[str, Any]],
    *,
    overcut: bool = False,
) -> UndercutSpeechVerdict:
    """Return whether an advisory line may quote sim + shadow (§5)."""
    shadow = _row_result(tool_rows, "shadow_strategy_evidence")
    state = str(shadow.get("shadow_state") or "")
    if state != "ok":
        return UndercutSpeechVerdict(False, f"shadow_{state or 'unavailable'}")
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
    sim = sim_seconds_from_rows(tool_rows)
    if sim is None:
        return UndercutSpeechVerdict(
            False,
            "sim_figure_missing",
            recommendation=recommendation,
            shadow_state=state,
        )
    traffic = _traffic_high(shadow)
    return UndercutSpeechVerdict(
        True,
        "ok",
        recommendation=recommendation,
        sim_loss_s=sim,
        traffic_high=traffic,
        shadow_state=state,
    )


def draft_undercut_line(verdict: UndercutSpeechVerdict, *, overcut: bool = False) -> Optional[str]:
    if not verdict.speakable or verdict.sim_loss_s is None:
        return None
    name = "Overcut" if overcut else "Undercut"
    loss = verdict.sim_loss_s
    parts = [
        f"{name} shows about {loss:g} seconds on the sim.",
        "Shadow estimate only.",
        "Not a pit call.",
    ]
    if verdict.traffic_high:
        parts.insert(2, "Traffic is not fully costed.")
    else:
        parts.insert(2, "No validated uncertainty band.")
    label = str(verdict.recommendation or "")
    if label:
        parts.append(_NOT_A_PIT)
    return " ".join(parts)


__all__ = [
    "UndercutSpeechVerdict",
    "draft_undercut_line",
    "sim_seconds_from_rows",
    "undercut_speakable",
]