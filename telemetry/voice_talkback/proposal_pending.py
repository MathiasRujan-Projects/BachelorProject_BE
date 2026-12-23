"""Session memory for a counter-proposal awaiting driver confirmation."""
from __future__ import annotations

import os
import re
import time
from typing import Any, Mapping, Optional

_CONFIRM_MARK = "confirm if you want"

_STORE: dict[str, dict[str, Any]] = {}

_PROPOSAL_RELATED_INTENTS = frozenset(
    {
        "PIT_PROPOSAL",
        "PIT_PLAN_CONFIRM",
        "PIT_PLAN_REJECT",
        "WHY_STOPS",
        "STOP_COMPARE",
    }
)

_BARE_CONFIRM = re.compile(
    r"^(?:yes|yeah|yep|yup|confirm|confirmed|do it|go ahead|"
    r"yes do that|yes confirm|yes please|confirm that)$"
)
_AFFIRM = re.compile(
    r"\b(yes|yeah|yep|yup|confirm(?:ing)?|confirmed|do it|go ahead|"
    r"i can do that|let's go|lets go|sounds good|agreed)\b"
)
_CONFIRMING_TWO_STOP = re.compile(
    r"\b(?:i am |i'm |i )?confirm(?:ing)?(?:\s+the)?\s+(?:two[- ]stop|two\s+stops?)\b",
    re.I,
)
_TWO_STOP_AFFIRM = re.compile(
    r"\b(two[- ]stop|two stops|go for two|do the two[- ]stop|on a two[- ]stop)\b"
)
_REJECT_BARE = re.compile(
    r"^(?:cancel|cancelled|never mind|no thanks|no)$"
)


def _ttl_s() -> float:
    try:
        return max(1.0, float(os.getenv("F1_PROPOSAL_PENDING_TTL_S", "120")))
    except (TypeError, ValueError):
        return 120.0


def _unrelated_limit() -> int:
    try:
        return max(1, int(os.getenv("F1_PROPOSAL_PENDING_UNRELATED_MAX", "2")))
    except (TypeError, ValueError):
        return 2


def _fold(text: str) -> str:
    raw = (
        str(text or "")
        .lower()
        .replace("'", "")
        .replace("\u2019", "")
        .replace("\u2018", "")
        .replace("`", "")
    )
    return " ".join(re.sub(r"[^a-z0-9]+", " ", raw).split())


def asks_confirmation(spoken: str) -> bool:
    return _CONFIRM_MARK in _fold(spoken)


def _expire_if_stale(session_uid: Any) -> None:
    key = str(session_uid or "")
    row = _STORE.get(key)
    if not isinstance(row, dict):
        return
    created = float(row.get("created_at") or 0.0)
    if created <= 0.0:
        return
    if time.monotonic() - created > _ttl_s():
        _STORE.pop(key, None)


def get_pending(session_uid: Any) -> Optional[dict[str, Any]]:
    _expire_if_stale(session_uid)
    row = _STORE.get(str(session_uid or ""))
    return dict(row) if isinstance(row, dict) else None


def clear_pending(session_uid: Any) -> None:
    _STORE.pop(str(session_uid or ""), None)


def set_pending_from_counterfactual(
    session_uid: Any,
    *,
    counterfactual: Mapping[str, Any],
    two_stop: bool = False,
    compound: Any = None,
    question: str = "",
) -> dict[str, Any]:
    """Remember the evaluated option the engineer offered for confirmation."""
    cand = counterfactual.get("candidate") if isinstance(counterfactual.get("candidate"), dict) else {}
    pit_laps = [int(lap) for lap in (cand.get("pit_laps") or []) if lap is not None]
    row = {
        "session_uid": str(session_uid or ""),
        "two_stop": bool(two_stop),
        "pit_laps": pit_laps,
        "pit_lap": pit_laps[0] if pit_laps else counterfactual.get("requested_lap"),
        "compound": compound,
        "counterfactual": dict(counterfactual),
        "question": str(question or ""),
        "validated": counterfactual.get("status") == "evaluated",
        "preferred": counterfactual.get("preferred"),
        "delta_s": counterfactual.get("delta_s"),
        "created_at": time.monotonic(),
        "unrelated_turns": 0,
    }
    _STORE[str(session_uid or "")] = row
    return row


def note_driver_turn(session_uid: Any, intent: str, *, settled: bool = False) -> None:
    """Age or drop pending when the driver changes topic without confirming."""
    key = str(session_uid or "")
    if settled:
        return
    _expire_if_stale(session_uid)
    row = _STORE.get(key)
    if not isinstance(row, dict):
        return
    if intent in _PROPOSAL_RELATED_INTENTS:
        row["unrelated_turns"] = 0
        return
    row["unrelated_turns"] = int(row.get("unrelated_turns") or 0) + 1
    if row["unrelated_turns"] >= _unrelated_limit():
        _STORE.pop(key, None)


def is_bare_confirmation(text: str) -> bool:
    """Bare utterances that mean yes to a pending proposal (not radio 'copy')."""
    folded = _fold(text)
    return bool(folded) and _BARE_CONFIRM.fullmatch(folded) is not None


def passes_transcript_gate_always(text: str) -> bool:
    """Short lines that always bypass the transcript gate."""
    return _fold(text) in {"confirm", "confirmed"}


def passes_transcript_gate_with_pending(text: str) -> bool:
    """Short acks that bypass the gate only when a proposal is waiting."""
    return _fold(text) in {
        "yes",
        "yeah",
        "yep",
        "yup",
        "do it",
        "go ahead",
    }


def is_proposal_rejection(
    text: str,
    pending: Optional[Mapping[str, Any]] = None,
) -> bool:
    if not isinstance(pending, dict):
        return False
    folded = _fold(text)
    if not folded:
        return False
    if _REJECT_BARE.fullmatch(folded):
        return True
    if re.search(r"\b(cancel|never mind|no thanks)\b", folded):
        return True
    if re.search(r"\bno\b", folded) and re.search(r"\b(one[- ]stop|current plan|model plan)\b", folded):
        return True
    if re.search(r"\b(stay on|sticking with|keep the|back to)\b", folded) and re.search(
        r"\b(current|one[- ]stop|model|your)\b", folded
    ):
        return True
    return False


def is_proposal_confirmation(
    text: str,
    pending: Optional[Mapping[str, Any]] = None,
    *,
    previous_intent: Optional[str] = None,
) -> bool:
    """Natural-language confirmation of a pending counter-proposal."""
    folded = _fold(text)
    if not folded:
        return False
    if is_proposal_rejection(text, pending):
        return False
    has_context = pending is not None or previous_intent == "PIT_PROPOSAL"
    if not has_context:
        return False
    if is_bare_confirmation(text):
        return True
    if pending and pending.get("two_stop") and _CONFIRMING_TWO_STOP.search(folded):
        return True
    if pending and pending.get("two_stop") and re.search(r"\bconfirm(?:ing)?\b", folded) and re.search(
        r"\btwo[- ]stop\b", folded
    ):
        return True
    if pending and pending.get("two_stop") and _TWO_STOP_AFFIRM.search(folded) and _AFFIRM.search(folded):
        return True
    if pending and not pending.get("two_stop") and _AFFIRM.search(folded) and not re.search(
        r"\b(two[- ]stop|what if|how about|should we)\b", folded
    ):
        return True
    if previous_intent == "PIT_PROPOSAL" and re.search(
        r"\b(confirm|confirmed|copy that|that is the plan|that's the plan)\b", folded
    ):
        return True
    return False


def resolve_proposal_followup(
    question: str,
    session_uid: Any,
    *,
    previous_intent: Optional[str] = None,
) -> Optional[str]:
    pending = get_pending(session_uid)
    if is_proposal_rejection(question, pending):
        return "PIT_PLAN_REJECT"
    if is_proposal_confirmation(question, pending, previous_intent=previous_intent):
        return "PIT_PLAN_CONFIRM"
    return None


def clear_pending_store() -> None:
    """Unit tests only."""
    _STORE.clear()


__all__ = [
    "asks_confirmation",
    "clear_pending",
    "clear_pending_store",
    "get_pending",
    "is_bare_confirmation",
    "is_proposal_confirmation",
    "is_proposal_rejection",
    "note_driver_turn",
    "passes_transcript_gate_always",
    "passes_transcript_gate_with_pending",
    "resolve_proposal_followup",
    "set_pending_from_counterfactual",
]