"""Speak a driver strategy proposal from the existing counterfactual.

Package 5 owns this module. It calls ``evaluate_proposal`` and
``speak_proposal`` and returns their comparison. It does not call
``pit_window.decide``, ``strategy_sim.simulate``, or ``decision_engine.decide``,
and it does not write brief ``action``.

A stale brief is "not current" and has no delta. The engineer asks the
driver to confirm only when the evaluator marks the proposal as the
preferred candidate. "Yes" stores a record. The spoken line says the plan
stays Phase 5's unless the strategy system adopts it.

Future hook, not implemented, owner approval required:
``LiveRaceEngineer.strategy_for`` may later grow one optional argument,
``confirmed_proposal``, defaulting to None. When the owner passes a
confirmed record from this memory, that caller may narrow the options it
already hands to ``simulate`` using arguments ``simulate`` already accepts.
``decide`` and ``simulate`` keep the signatures they have today. Until that
argument exists, a confirmed record changes nothing.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.memory import fold_text, is_confirmation
from telemetry.voice_talkback.counterfactual import evaluate_proposal, speak_proposal

logger = logging.getLogger(__name__)

# Documented for the owner. This package does not call strategy_for.
FUTURE_STRATEGY_HOOK = (
    "Add an optional confirmed_proposal argument on the caller in strategy_for, "
    "defaulting to None. When a confirmed driver proposal is passed, strategy_for "
    "may filter the options it already builds before it calls simulate, using only "
    "arguments simulate already accepts. Do not edit inside decide or simulate. "
    "Do not add parameters to pit_window.decide or strategy_sim.simulate. "
    "Phase 5 remains the only writer of brief action. A confirmed record stays "
    "inert until that caller argument is approved and added."
)

_STALE = "The call isn't current. I have not changed the plan."
_EXTEND_STAY = "Understood. We'll stay on the current plan."
_TRACK = (
    "The current model favors staying out. "
    "Boxing now would likely cost us track position."
)
_CONFIRM_ASK = (
    "Confirm if you want that considered. "
    "The plan stays Phase 5's unless the strategy system adopts it."
)
_CONFIRMED = "Confirmed. The plan stays Phase 5's unless the strategy system adopts it."
_NOTHING = "Nothing is confirmed. The plan stays Phase 5's unless the strategy system adopts it."
_UNCHANGED = "The current plan is unchanged."
_NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}


@dataclass(frozen=True)
class ProposalSpeech:
    """What the engineer says, plus the bookkeeping memory stores."""

    text: str
    facts_quoted: tuple[tuple[str, Any], ...] = ()
    delta_s: Optional[float] = None
    evaluation: Optional[dict[str, Any]] = None
    asked_confirmation: bool = False
    confirmed: bool = False
    pending: Optional[dict[str, Any]] = None
    clear_pending: bool = False
    store_confirmed: Optional[dict[str, Any]] = None
    request: Optional[dict[str, Any]] = None


def _count(token: str) -> Optional[int]:
    if token.isdigit():
        value = int(token)
        return value if value > 0 else None
    return _NUMBERS.get(token)


def _compound(folded: str) -> Optional[str]:
    for name in ("intermediate", "inters", "wets", "wet", "soft", "medium", "hard"):
        if re.search(rf"\b{name}s?\b", folded):
            if name.startswith("inter"):
                return "intermediates"
            if name.startswith("wet"):
                return "wets"
            return f"{name} tyres"
    return None


def parse_proposal(text: str) -> Optional[dict[str, Any]]:
    """Pull a box, an extend, or a two-stop out of the driver's line.

    Returns None for a bare confirmation and for anything that is not a
    strategy proposal. The lap is only set when the driver named one.
    """
    if is_confirmation(text):
        return None
    folded = fold_text(text)
    if not folded:
        return None
    two = re.search(r"\btwo stops?\b", folded) is not None
    compound = _compound(folded)
    base: dict[str, Any] = {
        "two_stop": two,
        "compound": compound,
        "extend": False,
        "lap": None,
        "offset": None,
        "driver_text": str(text),
    }
    offset = re.search(r"\b(?:box|pit|stop) in ([a-z0-9]+)\b", folded)
    if offset:
        count = _count(offset.group(1))
        if count is not None:
            return {**base, "kind": "box_in", "offset": count}
    if re.search(r"\b(?:box|pit|stop) now\b", folded) or folded in {"box now", "pit now"}:
        return {**base, "kind": "box_now"}
    extend_n = re.search(
        r"\b(?:extend|stay out)(?: for| by)? ([a-z0-9]+) (?:more )?laps?\b",
        folded,
    )
    if extend_n:
        count = _count(extend_n.group(1))
        if count is not None:
            return {**base, "kind": "extend", "offset": count, "extend": True}
    lap_match = re.search(r"\blap (\d{1,3})\b", folded)
    lap = int(lap_match.group(1)) if lap_match else None
    wants_extend = re.search(r"\b(?:extend|stay out)\b", folded) is not None
    if wants_extend and not re.search(r"\b(?:box|pit|stop) now\b", folded):
        if lap is not None:
            return {**base, "kind": "extend", "lap": lap, "extend": True}
        return {**base, "kind": "extend", "extend": True}
    if two and lap is not None:
        return {**base, "kind": "two_stop", "lap": lap, "two_stop": True}
    if two:
        return {**base, "kind": "two_stop", "two_stop": True}
    if lap is not None and re.search(r"\b(?:box|pit|stop|what if)\b", folded):
        return {**base, "kind": "box_lap", "lap": lap}
    return None


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _action_token(facts: RaceFacts) -> str:
    if not facts.decision_fresh or not facts.action:
        return ""
    return re.sub(r"[^A-Za-z0-9]+", "_", str(facts.action).strip()).strip("_").upper()


def _live_lap(facts: RaceFacts, ctx: Any) -> Optional[int]:
    fact = facts.live_lap
    if fact is not None and fact.fresh and fact.value is not None:
        number = _int(fact.value)
        if number is not None:
            return number
    if ctx is not None and getattr(ctx, "live_lap", None) is not None:
        return _int(ctx.live_lap)
    return None


def _box_now_lap(facts: RaceFacts, ctx: Any) -> Optional[int]:
    """The next entry after the published cost-basis lap, matching talkback."""
    basis: Mapping[str, Any] = {}
    strategy = getattr(ctx, "strategy", None) if ctx is not None else None
    if isinstance(strategy, Mapping):
        raw = strategy.get("cost_basis")
        if isinstance(raw, Mapping):
            basis = raw
    completed = _int(basis.get("lap"))
    if completed is None and ctx is not None:
        completed = _int(getattr(ctx, "completed_lap", None))
    if completed is None and facts.completed_lap is not None and facts.completed_lap.fresh:
        completed = _int(facts.completed_lap.value)
    if completed is not None:
        return completed + 1
    return _live_lap(facts, ctx)


def _requested_lap(request: Mapping[str, Any], facts: RaceFacts, ctx: Any) -> Optional[int]:
    kind = str(request.get("kind") or "")
    if kind == "box_now":
        return _box_now_lap(facts, ctx)
    if kind in {"box_in", "extend"} and request.get("offset") is not None:
        live = _live_lap(facts, ctx)
        count = _int(request.get("offset"))
        if live is None or count is None:
            return None
        return live + count
    return _int(request.get("lap"))


def _held(text: str, request: Mapping[str, Any], quoted: tuple[tuple[str, Any], ...] = ()) -> ProposalSpeech:
    return ProposalSpeech(
        text=text,
        facts_quoted=quoted,
        delta_s=None,
        evaluation=None,
        asked_confirmation=False,
        confirmed=False,
        pending=None,
        clear_pending=True,
        store_confirmed=None,
        request=dict(request),
    )


def _quoted(facts: RaceFacts, evaluated: Mapping[str, Any]) -> tuple[tuple[str, Any], ...]:
    """Published plan and the delta the evaluator actually returned."""
    rows: list[tuple[str, Any]] = []
    if facts.decision_fresh and facts.action:
        rows.append(("action", facts.action))
    for name in ("baseline_lap", "requested_lap", "delta_s"):
        if evaluated.get(name) is not None:
            rows.append((name, evaluated.get(name)))
    return tuple(rows)


def _prefers_current_stop(request: Mapping[str, Any], facts: RaceFacts, evaluated: Mapping[str, Any]) -> bool:
    """The vision stay-out line, only when this comparison supports it."""
    if str(request.get("kind") or "") != "box_now":
        return False
    if _action_token(facts) != "STAY_OUT":
        return False
    if evaluated.get("status") != "evaluated" or evaluated.get("preferred") != "baseline":
        return False
    delta = evaluated.get("delta_s")
    return isinstance(delta, (int, float)) and not isinstance(delta, bool) and float(delta) > 0


def _is_validated(evaluated: Mapping[str, Any]) -> bool:
    """A validated option is an evaluated candidate, not a tie or a slower stop."""
    if evaluated.get("status") != "evaluated" or evaluated.get("preferred") != "candidate":
        return False
    delta = evaluated.get("delta_s")
    return isinstance(delta, (int, float)) and not isinstance(delta, bool)


def _pending_from(request: Mapping[str, Any], facts: RaceFacts, evaluated: Mapping[str, Any]) -> dict[str, Any]:
    cand = evaluated.get("candidate") if isinstance(evaluated.get("candidate"), dict) else {}
    pit_laps = [int(lap) for lap in (cand.get("pit_laps") or []) if lap is not None]
    return {
        "validated": True,
        "driver_text": str(request.get("driver_text") or ""),
        "requested_lap": evaluated.get("requested_lap"),
        "baseline_lap": evaluated.get("baseline_lap"),
        "pit_laps": pit_laps,
        "kind": request.get("kind"),
        "two_stop": bool(request.get("two_stop")),
        "extend": bool(request.get("extend")),
        "compound": request.get("compound"),
        "status": evaluated.get("status"),
        "preferred": evaluated.get("preferred"),
        "delta_s": evaluated.get("delta_s"),
        "published_action": facts.action if facts.decision_fresh else None,
        "counterfactual": dict(evaluated),
    }


def respond_proposal(
    request: Mapping[str, Any],
    driver_text: str,
    facts: RaceFacts,
    ctx: Any = None,
) -> ProposalSpeech:
    """Compare one proposal with the published plan, or say the call is not current.

    ``driver_text`` is the line just spoken. ``request["driver_text"]`` is the
    proposal being compared, which a "that" follow-up keeps from the turn before.
    """
    stored = dict(request)
    if not stored.get("driver_text"):
        stored["driver_text"] = str(driver_text)
    if not facts.decision_fresh:
        return _held(_STALE, stored, (("decision_fresh", False),))
    kind = str(stored.get("kind") or "")
    bare_extend = (
        kind == "extend"
        and stored.get("lap") is None
        and stored.get("offset") is None
        and not stored.get("two_stop")
    )
    if bare_extend:
        token = _action_token(facts)
        if token == "STAY_OUT":
            return _held(_EXTEND_STAY, stored, (("action", facts.action),))
        if token == "BOX":
            return _held(
                "The current call is to box this lap. Tell me how many laps to extend. "
                "The plan stays Phase 5's.",
                stored,
                (("action", facts.action),),
            )
        return _held("Tell me the lap to compare. The plan stays Phase 5's.", stored, (("action", facts.action),))
    compound = stored.get("compound")
    if kind == "two_stop" and stored.get("lap") is None and stored.get("offset") is None:
        if ctx is None:
            return _held(
                "Tell me the first stop lap for a two-stop. The current plan stays as it is.",
                stored,
            )
        try:
            from telemetry.voice_talkback.counterfactual import speak_two_stop

            spoken, evaluated = speak_two_stop(ctx, compound=compound)
        except Exception:
            return _held(
                "Tell me the first stop lap for a two-stop. The current plan stays as it is.",
                stored,
            )
        if not isinstance(evaluated, dict) or evaluated.get("status") not in ("evaluated", "conditional"):
            fallback = " ".join(str(spoken or "").split())
            if not fallback:
                missing = (evaluated or {}).get("missing") if isinstance(evaluated, dict) else None
                reason = (missing[0] if isinstance(missing, list) and missing else None) or "a legal two-stop plan"
                fallback = (
                    f"I can't put a race time on a two-stop plan. Missing: {reason}. "
                    "The current plan stays as it is."
                )
            return _held(fallback, stored)
        text = " ".join(str(spoken or "").split())
        validated = _is_validated(evaluated)
        pending = _pending_from(stored, facts, evaluated) if validated else None
        delta = evaluated.get("delta_s")
        if not isinstance(delta, (int, float)) or isinstance(delta, bool):
            delta = None
        if validated:
            text = f"{text} {_CONFIRM_ASK}"
        return ProposalSpeech(
            text=text,
            facts_quoted=_quoted(facts, evaluated),
            delta_s=float(delta) if delta is not None else None,
            evaluation=evaluated,
            asked_confirmation=validated,
            confirmed=False,
            pending=pending,
            clear_pending=not validated,
            store_confirmed=None,
            request=stored,
        )
    lap = _requested_lap(stored, facts, ctx)
    if lap is None:
        if kind == "box_in" or (kind == "extend" and stored.get("offset") is not None):
            return _held(
                "I don't have the live lap, so I can't place that stop. The plan stays Phase 5's.",
                stored,
            )
        return _held("I don't have a lap to compare. The plan stays Phase 5's.", stored)
    if ctx is None:
        return _held(
            "I don't have the published plan to compare. The current plan is unchanged.",
            stored,
            (("action", facts.action),) if facts.action else (),
        )
    two_stop = bool(stored.get("two_stop"))
    try:
        comparison = evaluate_proposal(ctx, int(lap), compound=compound, two_stop=two_stop)
        spoken, evaluated = speak_proposal(ctx, int(lap), compound=compound, two_stop=two_stop)
    except Exception:
        return _held(f"I can't put a race time on that stop. {_UNCHANGED}", stored)
    if not isinstance(evaluated, dict):
        return _held(f"I can't put a race time on that stop. {_UNCHANGED}", stored)
    if evaluated.get("delta_s") != comparison.get("delta_s") or evaluated.get("preferred") != comparison.get("preferred"):
        return _held(f"I can't put a race time on that stop. {_UNCHANGED}", stored)
    text = " ".join(str(spoken or "").split())
    if _prefers_current_stop(stored, facts, evaluated):
        text = f"{_TRACK} {text}"
    validated = _is_validated(evaluated)
    pending = _pending_from(stored, facts, evaluated) if validated else None
    if validated:
        text = f"{text} {_CONFIRM_ASK}"
    delta = evaluated.get("delta_s")
    if not isinstance(delta, (int, float)) or isinstance(delta, bool):
        delta = None
    return ProposalSpeech(
        text=text,
        facts_quoted=_quoted(facts, evaluated),
        delta_s=delta,
        evaluation=evaluated,
        asked_confirmation=validated,
        confirmed=False,
        pending=pending,
        clear_pending=not validated,
        store_confirmed=None,
        request=stored,
    )


def _confirmation_reply(pending: Mapping[str, Any]) -> str:
    if pending.get("two_stop"):
        laps = pending.get("pit_laps") if isinstance(pending.get("pit_laps"), list) else []
        if len(laps) >= 2:
            return f"Copy, switching to the two-stop plan: box laps {int(laps[0])} and {int(laps[1])}."
        lap = pending.get("requested_lap")
        if lap is not None:
            return f"Copy, switching to the two-stop plan from lap {int(lap)}."
    lap = pending.get("requested_lap")
    if lap is not None:
        return f"Copy, switching to the stop on lap {int(lap)}."
    return _CONFIRMED


def confirm_pending(
    pending: Optional[Mapping[str, Any]],
    *,
    confirmation_text: str,
    session_uid: str,
) -> ProposalSpeech:
    """Store a confirmed proposal only when one validated option is waiting.

    The reply does not repeat a delta and does not write an action.
    """
    if not isinstance(pending, dict) or not pending.get("validated"):
        return ProposalSpeech(
            text=_NOTHING,
            facts_quoted=(),
            delta_s=None,
            evaluation=None,
            asked_confirmation=False,
            confirmed=False,
            pending=None,
            clear_pending=True,
            store_confirmed=None,
            request=None,
        )
    record = {
        "session_uid": session_uid,
        "driver_text": str(pending.get("driver_text") or ""),
        "confirmation_text": str(confirmation_text),
        "requested_lap": pending.get("requested_lap"),
        "baseline_lap": pending.get("baseline_lap"),
        "pit_laps": list(pending.get("pit_laps") or []),
        "kind": str(pending.get("kind") or ""),
        "two_stop": bool(pending.get("two_stop")),
        "extend": bool(pending.get("extend")),
        "compound": pending.get("compound"),
        "status": str(pending.get("status") or ""),
        "preferred": str(pending.get("preferred") or ""),
        "delta_s": pending.get("delta_s"),
        "published_action": pending.get("published_action"),
        "adopted_by_strategy": False,
        "counterfactual": pending.get("counterfactual"),
    }
    try:
        from telemetry.voice_talkback.driver_plan import persist_confirmed_counter_proposal

        persist_confirmed_counter_proposal(session_uid, record)
    except Exception:
        logger.warning(
            "persist_confirmed_counter_proposal failed for session %s",
            session_uid,
            exc_info=True,
        )
    quoted: tuple[tuple[str, Any], ...] = ()
    if pending.get("published_action"):
        quoted = (("action", pending.get("published_action")),)
    return ProposalSpeech(
        text=_confirmation_reply(pending),
        facts_quoted=quoted,
        delta_s=None,
        evaluation=None,
        asked_confirmation=False,
        confirmed=True,
        pending=None,
        clear_pending=True,
        store_confirmed=record,
        request=None,
    )


__all__ = [
    "FUTURE_STRATEGY_HOOK",
    "ProposalSpeech",
    "confirm_pending",
    "parse_proposal",
    "respond_proposal",
]
