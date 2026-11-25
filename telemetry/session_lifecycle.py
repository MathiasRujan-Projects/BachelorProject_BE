"""Pre-race and live session identity.

F1 26 does not send the session UDP packet in every pre-race menu. Circuit and
session_uid stay unknown until a session packet names both. This module never
invents a circuit from a missing packet, a track name, or a saved file that
does not itself contain a track id.

States
------
idle
    Startup. No manual circuit and no authoritative session packet.
pre_race_provisional
    The user selected a circuit, or adopted a saved snapshot/strategy that
    already names one. Not bound to a session_uid.
live_confirmed
    The first authoritative session packet matched that circuit, or there was
    nothing to match. A matching provisional plan is bound to that session_uid.
mismatch
    The packet's circuit is not the user's circuit. The user's choice stays
    visible and is not presented as the live session.
ended
    Final classification or a session-ended event for the live session.
interrupted
    The live session stopped without that clean end (game restart, a different
    session_uid, or an explicit interrupt).

Session rows are idempotent on session_uid. A repeated packet for the same uid
does not create another session. PostgreSQL already upserts ``session`` on
``session_uid``; this registry is the in-process guard and does not change the
schema.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

_lifecycle_logger = logging.getLogger("telemetry.session_lifecycle")

from telemetry.parser import TRACK_ID_TO_NAME

IDLE = "idle"
PRE_RACE_PROVISIONAL = "pre_race_provisional"
LIVE_CONFIRMED = "live_confirmed"
MISMATCH = "mismatch"
ENDED = "ended"
INTERRUPTED = "interrupted"

_PHASES = frozenset(
    {IDLE, PRE_RACE_PROVISIONAL, LIVE_CONFIRMED, MISMATCH, ENDED, INTERRUPTED}
)
_SOURCES = frozenset({"manual", "saved_snapshot", "saved_strategy"})

_LABELS = {
    IDLE: "Idle. No circuit selected and no UDP session.",
    PRE_RACE_PROVISIONAL: "Provisional circuit selection. Not confirmed by UDP.",
    LIVE_CONFIRMED: "Live session confirmed by a UDP session packet.",
    MISMATCH: "Live UDP circuit does not match the selected circuit. The selection was kept.",
    ENDED: "Session ended.",
    INTERRUPTED: "Session interrupted before a clean end.",
}


def known_circuit(track_id: Any) -> Optional[tuple[int, str]]:
    """Return ``(track_id, catalog name)`` only for an F1 26 circuit id."""
    try:
        number = int(track_id)
    except (TypeError, ValueError):
        return None
    name = TRACK_ID_TO_NAME.get(number)
    if not name:
        return None
    return number, name


def _canonical_uid(value: Any) -> Optional[str]:
    """Same signed/unsigned identity as the voice context, without importing it at load."""
    from telemetry.voice_talkback.context import uid_key

    key = uid_key(value)
    if key in (None, "0"):
        return None
    return key


def _session_block(document: Any) -> Optional[dict[str, Any]]:
    if not isinstance(document, dict):
        return None
    session = document.get("session")
    if isinstance(session, dict) and "track_id" in session:
        return session
    for key in ("current", "original"):
        block = document.get(key)
        if isinstance(block, dict) and isinstance(block.get("session"), dict):
            return block["session"]
    return None


@dataclass
class _SessionRecord:
    session_uid: str
    track_id: int
    track_name: str
    session_type: Optional[int] = None
    outcome: str = "live"
    observations: int = 1


@dataclass
class SessionLifecycle:
    """In-process lifecycle. Construct one per test; the app uses :func:`get_lifecycle`."""

    _phase: str = IDLE
    _choice_track: Optional[int] = None
    _choice_name: Optional[str] = None
    _choice_source: Optional[str] = None
    _choice_snapshot_uid: Optional[str] = None
    _choice_strategy_id: Optional[str] = None
    _live_key: Optional[str] = None
    _live_track: Optional[int] = None
    _live_name: Optional[str] = None
    _live_session_type: Optional[int] = None
    _bound: bool = False
    _binding_uid: Optional[str] = None
    _binding_track: Optional[int] = None
    _bound_history: list[str] = field(default_factory=list)
    _mismatch: Optional[dict[str, Any]] = None
    _track_conflict: Optional[dict[str, Any]] = None
    _sessions: dict[str, _SessionRecord] = field(default_factory=dict)
    _last_transition: Optional[dict[str, str]] = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def view(self) -> dict[str, Any]:
        with self._lock:
            return self._view_unlocked()

    def select_provisional(
        self,
        track_id: Any,
        *,
        source: str = "manual",
        track_name: Any = None,
        snapshot_session_uid: Any = None,
        strategy_id: Any = None,
    ) -> dict[str, Any]:
        """Record a circuit the user actually chose. Unknown ids are refused."""
        circuit = known_circuit(track_id)
        if circuit is None:
            return self._refuse("Choose a circuit from the F1 26 list. No circuit was assumed.")
        tid, name = circuit
        if track_name not in (None, "") and str(track_name) != name:
            return self._refuse("track_name does not match that track id. No circuit was assumed.")
        if source not in _SOURCES:
            return self._refuse("Circuit source must be manual, saved_snapshot, or saved_strategy.")
        with self._lock:
            self._choice_track = tid
            self._choice_name = name
            self._choice_source = source
            self._choice_snapshot_uid = _canonical_uid(snapshot_session_uid)
            self._choice_strategy_id = None if strategy_id in (None, "") else str(strategy_id)
            self._track_conflict = None
            if self._live_key and self._live_track is not None and self._phase in (
                LIVE_CONFIRMED,
                MISMATCH,
            ):
                if self._live_track == tid:
                    self._set_phase(LIVE_CONFIRMED, "selection_matches_live_session")
                    self._bind(self._live_key, tid)
                    self._mismatch = None
                else:
                    self._set_phase(MISMATCH, "selection_differs_from_live_session")
                    self._bound = False
                    self._mismatch = self._mismatch_block(self._live_track, self._live_name)
            else:
                if self._phase in (ENDED, INTERRUPTED):
                    self._live_key = None
                    self._live_track = None
                    self._live_name = None
                    self._live_session_type = None
                self._set_phase(PRE_RACE_PROVISIONAL, "circuit_selected")
                self._bound = False
                self._mismatch = None
            return self._ok(reason="circuit_selected")

    def adopt_saved_snapshot(self, document: Any) -> dict[str, Any]:
        """Enter pre-race from a snapshot that already stores a track id.

        A missing track id is refused. The snapshot's session_uid is remembered
        as a label and is not treated as the live session.
        """
        session = _session_block(document)
        if session is None:
            return self._refuse("Saved snapshot has no explicit circuit. No circuit was assumed.")
        return self.select_provisional(
            session.get("track_id"),
            source="saved_snapshot",
            track_name=session.get("track_name"),
            snapshot_session_uid=session.get("session_uid"),
        )

    def clear_provisional(self) -> dict[str, Any]:
        """Drop the user's circuit. A confirmed live session is left as live."""
        with self._lock:
            self._choice_track = None
            self._choice_name = None
            self._choice_source = None
            self._choice_snapshot_uid = None
            self._choice_strategy_id = None
            self._mismatch = None
            if self._phase == PRE_RACE_PROVISIONAL:
                self._set_phase(IDLE, "provisional_cleared")
                self._bound = False
            elif self._phase == MISMATCH and self._live_key:
                self._set_phase(LIVE_CONFIRMED, "provisional_cleared")
                self._bound = False
            return self._ok(reason="provisional_cleared")

    def observe_session(
        self,
        session_uid: Any,
        track_id: Any,
        *,
        track_name: Any = None,
        session_type: Any = None,
    ) -> dict[str, Any]:
        """Reconcile one authoritative UDP session packet. Idempotent on session_uid."""
        key = _canonical_uid(session_uid)
        if key is None:
            return self._refuse("session_uid_missing", ignored=True)
        circuit = known_circuit(track_id)
        if circuit is None:
            return self._refuse("track_not_identified", ignored=True)
        tid, catalog_name = circuit
        # The catalog name wins. A caller-supplied name is not a second circuit.
        del track_name
        try:
            kind = None if session_type in (None, "") else int(session_type)
        except (TypeError, ValueError):
            kind = None
        with self._lock:
            existing = self._sessions.get(key)
            interrupted_prior_uid: Optional[str] = None
            if existing is None:
                if self._live_key and self._live_key != key:
                    previous = self._sessions.get(self._live_key)
                    if previous is not None and previous.outcome == "live":
                        previous.outcome = "interrupted"
                        interrupted_prior_uid = self._live_key
                self._sessions[key] = _SessionRecord(
                    session_uid=key,
                    track_id=tid,
                    track_name=catalog_name,
                    session_type=kind,
                    outcome="live",
                    observations=1,
                )
                self._live_key = key
                self._live_track = tid
                self._live_name = catalog_name
                self._live_session_type = kind
                self._track_conflict = None
                self._reconcile(tid, catalog_name, key, "authoritative_session_packet")
                out = self._ok(created=True, reason="session_created")
                if interrupted_prior_uid is not None:
                    out["interrupted_prior_uid"] = interrupted_prior_uid
                return out
            existing.observations += 1
            if existing.track_id != tid:
                self._track_conflict = {
                    "session_uid": key,
                    "confirmed_track_id": existing.track_id,
                    "confirmed_track_name": existing.track_name,
                    "packet_track_id": tid,
                    "packet_track_name": catalog_name,
                    "user_choice_preserved": self._choice_track is not None,
                }
                self._bound = False
                self._mismatch = self._mismatch_block(existing.track_id, existing.track_name)
                self._set_phase(MISMATCH, "same_session_uid_reported_a_different_circuit")
                return self._ok(duplicate=True, reason="track_conflict")
            if existing.outcome == "ended":
                return self._ok(duplicate=True, reason="session_already_ended")
            if (
                self._live_key == key
                and existing.outcome == "live"
                and self._phase in (LIVE_CONFIRMED, MISMATCH)
            ):
                return self._ok(duplicate=True, reason="duplicate_session_packet")
            existing.outcome = "live"
            if kind is not None:
                existing.session_type = kind
            self._live_key = key
            self._live_track = tid
            self._live_name = catalog_name
            self._live_session_type = kind if kind is not None else self._live_session_type
            self._track_conflict = None
            self._reconcile(tid, catalog_name, key, "session_resumed")
            return self._ok(duplicate=True, reason="session_resumed")

    def note_ended(self, session_uid: Any, *, reason: str = "session_ended") -> dict[str, Any]:
        """Mark a known session ended. Does not invent a session from the event alone."""
        key = _canonical_uid(session_uid)
        if key is None:
            return self._refuse("session_uid_missing", ignored=True)
        with self._lock:
            row = self._sessions.get(key)
            if row is None:
                return self._refuse_unlocked("unknown_session", ignored=True)
            row.outcome = "ended"
            if self._live_key == key:
                self._bound = False
                self._set_phase(ENDED, reason or "session_ended")
            return self._ok(reason=reason or "session_ended")

    def note_interrupted(self, *, reason: str = "interrupted") -> dict[str, Any]:
        """The live session stopped without a final classification or SEND event."""
        with self._lock:
            if self._phase not in (LIVE_CONFIRMED, MISMATCH) or not self._live_key:
                return self._refuse_unlocked("not_live", ignored=True)
            row = self._sessions.get(self._live_key)
            if row is not None and row.outcome == "live":
                row.outcome = "interrupted"
            self._bound = False
            self._set_phase(INTERRUPTED, reason or "interrupted")
            return self._ok(reason=reason or "interrupted")

    def _reconcile(self, track_id: int, track_name: str, key: str, reason: str) -> None:
        if self._choice_track is None:
            self._mismatch = None
            self._bound = False
            self._set_phase(LIVE_CONFIRMED, reason)
            return
        if self._choice_track == track_id:
            self._mismatch = None
            self._bind(key, track_id)
            self._set_phase(LIVE_CONFIRMED, "provisional_track_matched")
            return
        self._bound = False
        self._mismatch = self._mismatch_block(track_id, track_name)
        self._set_phase(MISMATCH, "provisional_track_differs")

    def _bind(self, key: str, track_id: int) -> None:
        if self._binding_uid and self._binding_uid != key and self._binding_uid not in self._bound_history:
            self._bound_history.append(self._binding_uid)
        self._binding_uid = key
        self._binding_track = track_id
        self._bound = True

    def _mismatch_block(self, live_track: Optional[int], live_name: Optional[str]) -> dict[str, Any]:
        return {
            "user_track_id": self._choice_track,
            "user_track_name": self._choice_name,
            "live_track_id": live_track,
            "live_track_name": live_name,
            "live_session_uid": self._live_key,
            "user_choice_preserved": True,
        }

    def _set_phase(self, phase: str, reason: str) -> None:
        if phase not in _PHASES:
            return
        previous = self._phase
        self._phase = phase
        if previous != phase:
            self._last_transition = {"from": previous, "to": phase, "reason": reason}

    def _view_unlocked(self) -> dict[str, Any]:
        bound_now = self._phase == LIVE_CONFIRMED and self._bound and self._binding_uid is not None
        user_choice = None
        if self._choice_track is not None:
            user_choice = {
                "track_id": self._choice_track,
                "track_name": self._choice_name,
                "source": self._choice_source,
                "snapshot_session_uid": self._choice_snapshot_uid,
                "strategy_id": self._choice_strategy_id,
                "provisional": self._phase == PRE_RACE_PROVISIONAL,
            }
        live = None
        if self._live_key and self._live_track is not None:
            row = self._sessions.get(self._live_key)
            live = {
                "session_uid": self._live_key,
                "track_id": self._live_track,
                "track_name": self._live_name,
                "session_type": self._live_session_type,
                "authoritative": True,
                "outcome": None if row is None else row.outcome,
            }
        if self._phase == PRE_RACE_PROVISIONAL:
            identity = "provisional"
        elif self._phase == LIVE_CONFIRMED and bound_now:
            identity = "verified_binding"
        elif self._phase == LIVE_CONFIRMED:
            identity = "live_session"
        elif self._phase == MISMATCH:
            identity = "mismatch"
        elif self._phase == ENDED:
            identity = "ended"
        elif self._phase == INTERRUPTED:
            identity = "interrupted"
        else:
            identity = "none"
        return {
            "phase": self._phase,
            "label": _LABELS.get(self._phase, self._phase),
            "provisional": self._phase == PRE_RACE_PROVISIONAL,
            "identity": identity,
            "bound_to_session": bound_now,
            "operational_promoted": False,
            "user_choice": user_choice,
            "live": live,
            "binding": {
                "bound_to_session": bound_now,
                "session_uid": self._binding_uid if bound_now else None,
                "track_id": self._binding_track if bound_now else None,
                "prior_session_uids": list(self._bound_history) if bound_now else [],
            },
            "mismatch": None if self._phase != MISMATCH else self._mismatch,
            "track_conflict": self._track_conflict,
            "sessions": [
                {
                    "session_uid": row.session_uid,
                    "track_id": row.track_id,
                    "track_name": row.track_name,
                    "session_type": row.session_type,
                    "outcome": row.outcome,
                    "observations": row.observations,
                }
                for row in self._sessions.values()
            ],
            "session_count": len(self._sessions),
            "last_transition": self._last_transition,
        }

    def _ok(self, *, created: bool = False, duplicate: bool = False, reason: str = "") -> dict[str, Any]:
        view = self._view_unlocked()
        return {
            "ok": True,
            "ignored": False,
            "created": created,
            "duplicate": duplicate,
            "reason": reason,
            "error": None,
            "lifecycle": view,
        }

    def _refuse(self, error: str, *, ignored: bool = False) -> dict[str, Any]:
        with self._lock:
            return self._refuse_unlocked(error, ignored=ignored)

    def _refuse_unlocked(self, error: str, *, ignored: bool = False) -> dict[str, Any]:
        view = self._view_unlocked()
        return {
            "ok": False,
            "ignored": ignored,
            "created": False,
            "duplicate": False,
            "reason": error,
            "error": error,
            "lifecycle": view,
        }


_GUARD = threading.Lock()
_LIFECYCLE: Optional[SessionLifecycle] = None
_LIFECYCLE_OBSERVERS: list[Callable[[str, dict[str, Any]], None]] = []


def get_lifecycle() -> SessionLifecycle:
    global _LIFECYCLE
    with _GUARD:
        if _LIFECYCLE is None:
            _LIFECYCLE = SessionLifecycle()
        return _LIFECYCLE


def reset_lifecycle() -> SessionLifecycle:
    """Replace the process lifecycle. Tests use this so packets cannot leak across cases."""
    global _LIFECYCLE
    with _GUARD:
        _LIFECYCLE = SessionLifecycle()
        return _LIFECYCLE


def register_lifecycle_observer(callback: Callable[[str, dict[str, Any]], None]) -> None:
    """Optional hooks (e.g. user DB) invoked after lifecycle transitions. Never raises."""
    if callback not in _LIFECYCLE_OBSERVERS:
        _LIFECYCLE_OBSERVERS.append(callback)


def _emit_lifecycle(event: str, payload: dict[str, Any]) -> None:
    for observer in _LIFECYCLE_OBSERVERS:
        try:
            observer(event, payload)
        except Exception:
            _lifecycle_logger.exception("lifecycle observer failed for %s", event)


def note_authoritative_udp_session(
    session_uid: Any,
    track_id: Any,
    *,
    track_name: Any = None,
    session_type: Any = None,
    player_car_index: Any = None,
    total_laps: Any = None,
) -> dict[str, Any]:
    """Record one authoritative UDP session packet. Idempotent on session_uid.

    The API process is the only writer. Its UDP listener records a session
    packet through ``TelemetryState.update``. The live race engineer does not
    call this: that process has a separate lifecycle object, so a write there
    would miss the driver's provisional choice. The engineer reads
    ``session_lifecycle`` from the ``/telemetry`` payload instead.
    """
    result = get_lifecycle().observe_session(
        session_uid,
        track_id,
        track_name=track_name,
        session_type=session_type,
    )
    try:
        from telemetry.userdb.hooks import notify_prior_session_interrupted, notify_session_confirmed

        prior = result.get("interrupted_prior_uid")
        if prior:
            notify_prior_session_interrupted(prior, reason="superseded_session_uid")
        notify_session_confirmed(
            result,
            session_uid=session_uid,
            track_id=track_id,
            session_type=session_type,
            player_car_index=player_car_index,
            total_laps=total_laps,
        )
    except Exception:
        _lifecycle_logger.debug("userdb confirm hook skipped", exc_info=True)
    return result


def note_session_ended(session_uid: Any, *, reason: str = "session_ended") -> dict[str, Any]:
    result = get_lifecycle().note_ended(session_uid, reason=reason)
    try:
        from telemetry.userdb.hooks import notify_session_ended

        notify_session_ended(session_uid, reason=reason)
    except Exception:
        _lifecycle_logger.debug("userdb ended hook skipped", exc_info=True)
    return result


def note_race_interrupted(*, reason: str = "interrupted") -> dict[str, Any]:
    result = get_lifecycle().note_interrupted(reason=reason)
    try:
        from telemetry.userdb.hooks import notify_session_interrupted

        notify_session_interrupted(reason=reason)
    except Exception:
        _lifecycle_logger.debug("userdb interrupted hook skipped", exc_info=True)
    return result


def select_provisional_circuit(
    track_id: Any,
    *,
    source: str = "manual",
    track_name: Any = None,
    snapshot_session_uid: Any = None,
    strategy_id: Any = None,
) -> dict[str, Any]:
    return get_lifecycle().select_provisional(
        track_id,
        source=source,
        track_name=track_name,
        snapshot_session_uid=snapshot_session_uid,
        strategy_id=strategy_id,
    )


def adopt_saved_snapshot(document: Any) -> dict[str, Any]:
    return get_lifecycle().adopt_saved_snapshot(document)
