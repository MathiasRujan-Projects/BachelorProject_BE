"""Grounded strategy rationale and counter-proposal speech (Build 2.4)."""
from __future__ import annotations

import re
from typing import Any, Optional

from telemetry.engineer_v2.conversation import _finish, speak_seconds
from telemetry.voice_talkback.context import RaceContext
from telemetry.voice_talkback.counterfactual import NEAR_TIE_S, baseline_lap, evaluate_proposal, evaluate_two_stop

_PLAN_STOPS = re.compile(r"\blap\s+\d+", re.I)


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def remaining_green_laps(ctx: RaceContext) -> Optional[int]:
    """Laps left at green-flag race pace from the published cost basis."""
    basis = (ctx.strategy or {}).get("cost_basis")
    if isinstance(basis, dict):
        total = _int(basis.get("total_laps")) or ctx.total_laps
        completed = _int(basis.get("lap"))
        if total is not None and completed is not None and total > completed:
            return total - completed
    total = _int((ctx.strategy or {}).get("total_laps")) or ctx.total_laps
    live = ctx.completed_lap if ctx.completed_lap is not None else ctx.live_lap
    if total is not None and live is not None:
        left = total - int(live)
        return left if left > 0 else None
    return None


def recovery_per_lap_s(delta_s: float, laps_remaining: int) -> float:
    if laps_remaining <= 0:
        return 0.0
    return round(float(delta_s) / float(laps_remaining), 3)


def speak_recovery_pace(delta_s: float, laps_remaining: int) -> str:
    """How much faster per lap is needed to recover ``delta_s`` over ``laps_remaining`` laps."""
    if laps_remaining <= 0 or float(delta_s) <= NEAR_TIE_S:
        return ""
    per_lap = recovery_per_lap_s(delta_s, laps_remaining)
    if per_lap < 0.05:
        return ""
    if per_lap < 1.0:
        tenths = round(per_lap * 10.0, 1)
        unit = "tenth" if abs(tenths - 1.0) < 0.05 else "tenths"
        amount = f"{tenths:.1f}".rstrip("0").rstrip(".")
        return (
            f"You would need about {amount} {unit} a lap faster over the remaining "
            f"{laps_remaining} laps to recover that."
        )
    spoken = speak_seconds(per_lap)
    return (
        f"You would need about {spoken} a lap faster over the remaining "
        f"{laps_remaining} laps to recover that."
    )


def attach_recovery_fields(evaluation: dict[str, Any], ctx: RaceContext) -> None:
    """Add derived recovery fields for grounding checks."""
    delta = evaluation.get("delta_s")
    remaining = remaining_green_laps(ctx)
    if not isinstance(delta, (int, float)) or remaining is None or remaining <= 0:
        return
    if float(delta) <= NEAR_TIE_S:
        return
    per_lap = recovery_per_lap_s(float(delta), remaining)
    recovery = speak_recovery_pace(float(delta), remaining)
    evaluation["laps_remaining"] = remaining
    evaluation["recovery_per_lap_s"] = per_lap
    evaluation["recovery_per_lap_spoken"] = recovery
    phrases = list(evaluation.get("spoken_phrases") or [])
    if recovery:
        phrases.append(recovery)
    if per_lap >= 1.0:
        phrases.append(speak_seconds(per_lap))
    elif per_lap >= 0.05:
        tenths = round(per_lap * 10.0, 1)
        amount = f"{tenths:.1f}".rstrip("0").rstrip(".")
        phrases.extend([amount, f"{amount} tenths", f"{amount} tenths a lap"])
    phrases.append(str(remaining))
    evaluation["spoken_phrases"] = list(dict.fromkeys(p for p in phrases if p))


def counter_proposal_suffix(evaluation: dict[str, Any], ctx: RaceContext) -> str:
    delta = evaluation.get("delta_s")
    if evaluation.get("preferred") != "baseline":
        return ""
    if not isinstance(delta, (int, float)) or float(delta) <= NEAR_TIE_S:
        return ""
    remaining = remaining_green_laps(ctx)
    if remaining is None:
        return "Are you sure you want the slower plan?"
    recovery = speak_recovery_pace(float(delta), remaining)
    if recovery:
        return f"{recovery} Confirm if you want that considered."
    return "Are you sure you want the slower plan? Confirm if you want that considered."


def _stop_count(ctx: RaceContext) -> Optional[int]:
    plan = str((ctx.strategy or {}).get("plan") or "")
    from_plan = len(_PLAN_STOPS.findall(plan))
    stops = (ctx.strategy or {}).get("stops")
    list_count = len(stops) if isinstance(stops, list) and stops else 0
    if from_plan and list_count:
        return max(from_plan, list_count)
    if from_plan:
        return from_plan
    if list_count:
        return list_count
    return None


def speak_strategy_rationale(
    ctx: RaceContext,
    *,
    explain: bool = True,
    asked_stops: Optional[int] = None,
) -> tuple[str, dict[str, Any]]:
    """Why the published stop count wins versus the main alternative (simulator-backed)."""
    strategy = ctx.strategy or {}
    if not strategy.get("available"):
        return (
            "Strategy is not in the brief right now.",
            {"status": "unavailable"},
        )
    plan_noun = str(strategy.get("plan") or "the published plan").strip()
    current = _stop_count(ctx)
    base_lap = baseline_lap(ctx)
    base_phrase = f"lap {base_lap}" if base_lap is not None else "our stop"
    attach: dict[str, Any] = {
        "status": "evaluated",
        "plan": plan_noun,
        "stop_count": current,
        "baseline_lap": base_lap,
    }
    if asked_stops == 2 or (asked_stops is None and current == 1):
        evaluation = evaluate_two_stop(ctx)
        attach.update(evaluation)
        attach_recovery_fields(attach, ctx)
        if evaluation.get("status") != "evaluated":
            missing = (evaluation.get("missing") or ["the alternative plan"])[0]
            return (
                _finish(
                    f"We are on a one-stop, {base_phrase}. "
                    f"I cannot score a two-stop right now: {missing}."
                ),
                attach,
            )
        delta = float(evaluation["delta_s"])
        factor = (evaluation.get("factors") or [{}])[0]
        factor_name = str(factor.get("name") or "the stint model")
        cand = evaluation.get("candidate") if isinstance(evaluation.get("candidate"), dict) else {}
        pit_laps = [int(lap) for lap in (cand.get("pit_laps") or []) if lap is not None]
        laps_bit = " and ".join(str(l) for l in pit_laps) if pit_laps else "the planned stops"
        if abs(delta) < NEAR_TIE_S:
            return (
                _finish(
                    f"One-stop to {base_phrase} is about even with a two-stop on laps {laps_bit}. "
                    "I would keep the current call."
                ),
                attach,
            )
        if delta > 0:
            reason = f"{factor_name} and an extra pit stop"
            text = (
                f"We are on a one-stop to {base_phrase}. "
                f"A two-stop on laps {laps_bit} costs about {delta:.1f} seconds, mostly {reason}. "
                f"That is why we are staying on the one-stop."
            )
        else:
            text = (
                f"A two-stop on laps {laps_bit} looks about {abs(delta):.1f} seconds faster, "
                f"but the call is still one-stop to {base_phrase} until strategy updates it."
            )
        if explain and delta > 0:
            remain = remaining_green_laps(ctx)
            if remain:
                text += " " + speak_recovery_pace(delta, remain)
        return (_finish(text), attach)
    if asked_stops == 1 and current == 2:
        evaluation = evaluate_proposal(ctx, base_lap or 0, two_stop=False)
        attach.update(evaluation)
        if evaluation.get("status") != "evaluated" or base_lap is None:
            return (
                _finish(f"The plan is a two-stop: {plan_noun}. I cannot score a one-stop alternative right now."),
                attach,
            )
        delta = float(evaluation["delta_s"])
        if abs(delta) < NEAR_TIE_S:
            return (_finish(f"Two-stop plan {plan_noun} is about even with a single stop at {base_phrase}."), attach)
        if delta > 0:
            text = (
                f"We are on a two-stop: {plan_noun}. "
                f"A one-stop at {base_phrase} would cost about {delta:.1f} seconds. "
                "That is why we are keeping two stops."
            )
        else:
            text = (
                f"A one-stop at {base_phrase} looks about {abs(delta):.1f} seconds faster, "
                f"but the call stays on two stops: {plan_noun}."
            )
        return (_finish(text), attach)
    if current is not None:
        noun = "one stop" if current == 1 else f"{current} stops"
        return (
            _finish(f"The call is {noun}, {plan_noun}. I do not have another scored stop count to compare."),
            attach,
        )
    return (_finish(f"The plan is {plan_noun}."), attach)


__all__ = [
    "attach_recovery_fields",
    "counter_proposal_suffix",
    "recovery_per_lap_s",
    "remaining_green_laps",
    "speak_recovery_pace",
    "speak_strategy_rationale",
]