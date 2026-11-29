"""Session memory for a counter-proposal awaiting driver confirmation."""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional

_CONFIRM_MARK = "confirm if you want"

_STORE: dict[str, dict[str, Any]] = {}

_BARE_CONFIRM = re.compile(
    r"^(?:yes|yeah|yep|yup|confirm|confirmed|copy|do it|go ahead|"
    r"yes do that|yes confirm|yes please|confirm that|never mind|cancel)$"
)
_AFFIRM = re.compile(
    r"\b(yes|yeah|yep|yup|confirm|confirmed|copy|do it|go ahead|"
    r"i can do that|let's go|lets go|sounds good|agreed)\b"
)
_TWO_STOP_AFFIRM = re.compile(
    r"\b(two[- ]stop|two stops|go for two|do the two[- ]stop|on a two[- ]stop)\b"
)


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


def get_pending(session_uid: Any) -> Optional[dict[str, Any]]:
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
    }
    _STORE[str(session_uid or "")] = row
    return row


def is_bare_confirmation(text: str) -> bool:
    folded = _fold(text)
    return bool(folded) and _BARE_CONFIRM.fullmatch(folded) is not None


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
    has_context = pending is not None or previous_intent == "PIT_PROPOSAL"
    if not has_context:
        return False
    if is_bare_confirmation(text):
        return True
    if _BARE_CONFIRM.fullmatch(folded):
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
    "set_pending_from_counterfactual",
]