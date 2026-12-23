"""
Track status watcher: safety car, virtual safety car and red flag.

Pure state machine over the live ``/telemetry`` snapshot. No I/O, no clock, no ML.
The live engineer calls ``TrackStatusWatcher.update(telemetry)`` on every poll
(about once a second) and gets back the transitions seen since the last call.

Inputs (all already in the live snapshot):

``session_data.safety_car_status``
    0 none, 1 full safety car, 2 virtual safety car, 3 formation lap
    (PacketSessionData ``m_safetyCarStatus``). This is the source of truth for
    SC / VSC deployed and over.
``events_recent``
    Bounded history of event packets (``state.EVENTS_RECENT_MAX``). ``SCAR`` with
    ``event_type`` 1 (returning) says the safety car comes in at the end of this
    lap. ``RDFL`` is a red flag and ``LGOT`` the lights out that end it.
    ``events`` alone is not enough: it holds only the newest event.

Events emitted, once per transition::

    sc_deployed   green or VSC -> full safety car
    vsc_deployed  green -> virtual safety car
    sc_ending     SCAR "returning" while the safety car is out
    restart       safety car / VSC / red flag over (green again)
    red_flag      RDFL

Status is debounced (``debounce`` consecutive identical readings) so one bad
packet does not open the radio. The first reading only sets the baseline: a
watcher started mid-race stays quiet unless ``announce_initial`` is set.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Optional

SC_NONE = 0
SC_FULL = 1
SC_VSC = 2
SC_FORMATION = 3

PHASE_GREEN = "green"
PHASE_VSC = "vsc"
PHASE_SC = "sc"
PHASE_RED = "red"
PHASE_FORMATION = "formation"

KIND_SC_DEPLOYED = "sc_deployed"
KIND_VSC_DEPLOYED = "vsc_deployed"
KIND_SC_ENDING = "sc_ending"
KIND_RESTART = "restart"
KIND_RED_FLAG = "red_flag"

# PacketEventData SafetyCar.eventType
SCAR_DEPLOYED = 0
SCAR_RETURNING = 1
SCAR_RETURNED = 2
SCAR_RESUME_RACE = 3

DEFAULT_DEBOUNCE = 2
_SEEN_MAX = 128


@dataclass(frozen=True)
class TrackEvent:
    kind: str
    phase: str
    lap: Optional[int] = None
    session_time: Optional[float] = None

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "phase": self.phase, "lap": self.lap, "session_time": self.session_time}


def _int(v: Any) -> Optional[int]:
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _float(v: Any) -> Optional[float]:
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _phase_for_status(status: int) -> str:
    if status == SC_FULL:
        return PHASE_SC
    if status == SC_VSC:
        return PHASE_VSC
    if status == SC_FORMATION:
        return PHASE_FORMATION
    return PHASE_GREEN


def is_telemetry_gap(telemetry: Optional[dict[str, Any]]) -> bool:
    """A missing poll is not a race-state change.

    Safety car, red flag, restart and a new session are read only from a
    packet that names a session. ``session_uid`` 0 is the listener's empty value.
    """
    if not isinstance(telemetry, dict):
        return True
    uid = _int(telemetry.get("session_uid"))
    return uid is None or uid == 0


def live_status(telemetry: Optional[dict[str, Any]]) -> Optional[int]:
    """``safety_car_status`` from a live snapshot, or None when it is not there."""
    if not isinstance(telemetry, dict):
        return None
    sd = telemetry.get("session_data")
    if not isinstance(sd, dict):
        return None
    status = _int(sd.get("safety_car_status"))
    if status is None or status < 0 or status > 3:
        return None
    return status


def live_lap(telemetry: dict[str, Any]) -> Optional[int]:
    lap = telemetry.get("lap") if isinstance(telemetry.get("lap"), dict) else {}
    rs = telemetry.get("race_state") if isinstance(telemetry.get("race_state"), dict) else {}
    for v in (lap.get("current_lap_num"), rs.get("lap_number")):
        n = _int(v)
        if n is not None and n >= 1:
            return n
    return None


def _event_key(ev: dict[str, Any]) -> str:
    return json.dumps(
        [ev.get("event_type"), ev.get("timestamp"), ev.get("vehicle_idx"), ev.get("event_details")],
        sort_keys=True,
        default=str,
    )


@dataclass
class TrackStatusWatcher:
    debounce: int = DEFAULT_DEBOUNCE
    announce_initial: bool = False

    phase: str = PHASE_GREEN
    # How many events of each kind this session (for the brief / tests).
    counts: dict[str, int] = field(default_factory=dict)

    _session_uid: Optional[int] = None
    _started: bool = False
    _candidate: Optional[int] = None
    _candidate_n: int = 0
    _accepted: int = SC_NONE
    _seen: list[str] = field(default_factory=list)
    _seen_set: set[str] = field(default_factory=set)
    _ending_sent: bool = False

    # -- state ---------------------------------------------------------------

    @property
    def active(self) -> bool:
        """A race-control period is running: SC, VSC or red flag."""
        return self.phase in (PHASE_SC, PHASE_VSC, PHASE_RED)

    def reset(self) -> None:
        self.phase = PHASE_GREEN
        self.counts = {}
        self._started = False
        self._candidate = None
        self._candidate_n = 0
        self._accepted = SC_NONE
        self._seen = []
        self._seen_set = set()
        self._ending_sent = False

    def _remember(self, key: str) -> bool:
        """True when the key is new."""
        if key in self._seen_set:
            return False
        self._seen.append(key)
        self._seen_set.add(key)
        if len(self._seen) > _SEEN_MAX:
            self._seen_set.discard(self._seen.pop(0))
        return True

    def _emit(self, out: list[TrackEvent], kind: str, telemetry: dict[str, Any]) -> None:
        self.counts[kind] = self.counts.get(kind, 0) + 1
        out.append(
            TrackEvent(
                kind=kind,
                phase=self.phase,
                lap=live_lap(telemetry),
                session_time=_float(telemetry.get("session_time")),
            )
        )

    # -- update --------------------------------------------------------------

    def update(self, telemetry: Optional[dict[str, Any]]) -> list[TrackEvent]:
        """Transitions since the last call, oldest first. Empty when nothing changed."""
        if not isinstance(telemetry, dict):
            return []
        uid = _int(telemetry.get("session_uid"))
        if uid is not None and uid != 0 and uid != self._session_uid:
            self.reset()
            self._session_uid = uid

        out: list[TrackEvent] = []
        status = live_status(telemetry)
        recent = telemetry.get("events_recent")
        events = [e for e in recent if isinstance(e, dict)] if isinstance(recent, list) else []

        if not self._started:
            if status is None:
                return []
            self._started = True
            self._accepted = status
            self.phase = _phase_for_status(status)
            for ev in events:
                self._remember(_event_key(ev))
            if self.announce_initial and self.phase in (PHASE_SC, PHASE_VSC):
                self._emit(out, KIND_SC_DEPLOYED if self.phase == PHASE_SC else KIND_VSC_DEPLOYED, telemetry)
            return out

        # Race-control events first: they are exact, status is debounced.
        for ev in events:
            if not self._remember(_event_key(ev)):
                continue
            code = str(ev.get("event_type") or "")
            details = ev.get("event_details") if isinstance(ev.get("event_details"), dict) else {}
            if code == "RDFL":
                if self.phase != PHASE_RED:
                    self.phase = PHASE_RED
                    self._ending_sent = False
                    self._emit(out, KIND_RED_FLAG, telemetry)
            elif code == "LGOT":
                if self.phase == PHASE_RED:
                    self.phase = _phase_for_status(self._accepted)
                    if self.phase == PHASE_FORMATION:
                        self.phase = PHASE_GREEN
                    self._emit(out, KIND_RESTART, telemetry)
                elif self.phase == PHASE_FORMATION:
                    self.phase = PHASE_GREEN
            elif code == "SCAR":
                if (
                    _int(details.get("event_type")) == SCAR_RETURNING
                    and self.phase == PHASE_SC
                    and not self._ending_sent
                ):
                    self._ending_sent = True
                    self._emit(out, KIND_SC_ENDING, telemetry)

        if status is None:
            return out

        if status == self._accepted:
            self._candidate = None
            self._candidate_n = 0
            return out
        if status == self._candidate:
            self._candidate_n += 1
        else:
            self._candidate = status
            self._candidate_n = 1
        if self._candidate_n < max(1, int(self.debounce)):
            return out

        previous_phase = self.phase
        self._accepted = status
        self._candidate = None
        self._candidate_n = 0
        new_phase = _phase_for_status(status)

        if previous_phase == PHASE_RED:
            # The red flag ends on lights out, not on the status field.
            return out
        if new_phase == PHASE_FORMATION:
            self.phase = PHASE_FORMATION
            return out
        self.phase = new_phase
        if new_phase == PHASE_SC:
            self._ending_sent = False
            self._emit(out, KIND_SC_DEPLOYED, telemetry)
        elif new_phase == PHASE_VSC:
            self._emit(out, KIND_VSC_DEPLOYED, telemetry)
        elif new_phase == PHASE_GREEN and previous_phase in (PHASE_SC, PHASE_VSC):
            self._ending_sent = False
            self._emit(out, KIND_RESTART, telemetry)
        return out
