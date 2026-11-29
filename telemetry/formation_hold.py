"""Race formation hold before lights-out (LGOT).

While ``safety_car_status == 3`` in a race session and lights are still out, samples are not
counted as race laps. After LGOT, game lap counters are mapped to race laps for both common
UDP variants (formation and lap 1 both on counter 1, or formation then increment).

Passthrough mode stays the default until formation status is observed, so dry replays without a
formation lap are unchanged.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from telemetry.phase9_radio import RACE_SESSIONS
from telemetry.track_status import SC_FORMATION, SC_FULL, SC_VSC, live_status

logger = logging.getLogger("telemetry.formation_hold")

FORMATION_LGOT_TIMEOUT_S = 120.0
GREEN_DEBOUNCE_S = 1.0
GREEN_DEBOUNCE_PACKETS = 2

_LAP_TABLES = frozenset(
    {
        "race_state",
        "tyre_state",
        "strategy_state",
        "car_telemetry",
        "car_motion",
        "setup_adjust",
    }
)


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


def _session_type(parsed: dict[str, Any]) -> Optional[int]:
    session = parsed.get("session") if isinstance(parsed.get("session"), dict) else {}
    sd = parsed.get("session_data") if isinstance(parsed.get("session_data"), dict) else {}
    return _int(sd.get("session_type", session.get("session_type")))


def _safety_status(parsed: dict[str, Any]) -> Optional[int]:
    session = parsed.get("session") if isinstance(parsed.get("session"), dict) else {}
    sd = parsed.get("session_data") if isinstance(parsed.get("session_data"), dict) else {}
    return _int(sd.get("safety_car_status", session.get("safety_car_status")))


def _session_time_s(parsed: dict[str, Any]) -> Optional[float]:
    try:
        return float(parsed.get("session_time"))
    except (TypeError, ValueError):
        return None


def _game_lap(parsed: dict[str, Any]) -> Optional[int]:
    raw = _int(parsed.get("_game_lap_raw"))
    if raw is not None:
        return raw
    lap = parsed.get("lap") if isinstance(parsed.get("lap"), dict) else {}
    rs = parsed.get("race_state") if isinstance(parsed.get("race_state"), dict) else {}
    for v in (lap.get("current_lap_num"), rs.get("lap_number")):
        n = _int(v)
        if n is not None:
            return n
    return None


def _has_event(parsed: dict[str, Any], code: str) -> bool:
    ev = parsed.get("events") if isinstance(parsed.get("events"), dict) else {}
    if str(ev.get("event_type") or "") == code:
        return True
    recent = parsed.get("events_recent")
    if isinstance(recent, list):
        return any(isinstance(e, dict) and str(e.get("event_type") or "") == code for e in recent)
    return False


def _event_lgot(parsed: dict[str, Any]) -> bool:
    return _has_event(parsed, "LGOT")


def _fitted_compound(parsed: dict[str, Any]) -> Optional[int]:
    tyres = parsed.get("tyre_data") if isinstance(parsed.get("tyre_data"), dict) else {}
    for key in ("tyre_compound_actual", "tyre_compound_visual", "tyre_compound"):
        n = _int(tyres.get(key))
        if n is not None and n > 0:
            return n
    return None


def _log_counter_diagnostic(state: "SessionFormation", parsed: dict[str, Any], milestone: str) -> None:
    stype = _session_type(parsed)
    safety = _safety_status(parsed)
    game_lap = _game_lap(parsed)
    logger.info(
        "formation_counter session=%s milestone=%s session_type=%s safety_car_status=%s "
        "raw_game_lap=%s lgot_seen=%s counter_mode=%s race_lap=%s",
        state.session_uid,
        milestone,
        stype,
        safety,
        game_lap,
        state.lgot_seen,
        state.counter_mode,
        state.race_lap(game_lap),
    )


@dataclass
class SessionFormation:
    session_uid: int
    passthrough: bool = True
    formation_seen: bool = False
    before_lgot: bool = False
    lgot_seen: bool = False
    lgot_game_lap: Optional[int] = None
    first_game_lap_after_lgot: Optional[int] = None
    anchor_game_lap: int = 1
    lights_snapshot: dict[str, Any] = field(default_factory=dict)
    counter_mode: Optional[str] = None  # "shared_one" | "increments"
    formation_game_lap: Optional[int] = None
    formation_started_session_s: Optional[float] = None
    left_formation_status_s: Optional[float] = None
    last_safety_status: Optional[int] = None
    green_status_streak: int = 0
    first_green_session_s: Optional[float] = None
    pending_synthetic_reason: Optional[str] = None
    diag_logged_race_lap_1: bool = False
    diag_logged_race_lap_2: bool = False
    synthetic_lgot_reason: Optional[str] = None

    def _commit_lights_out(
        self,
        parsed: dict[str, Any],
        game_lap: Optional[int],
        *,
        synthetic: bool,
        reason: str,
        status: int,
    ) -> None:
        if self.lgot_seen:
            return
        if synthetic and status == SC_FORMATION:
            self.pending_synthetic_reason = reason
            return
        self.pending_synthetic_reason = None
        self.lgot_seen = True
        self.before_lgot = False
        self.lgot_game_lap = game_lap if game_lap is not None else 1
        self.anchor_game_lap = int(self.lgot_game_lap)
        self.lights_snapshot = {
            "compound": _fitted_compound(parsed),
            "tyre_age": _int(
                (parsed.get("tyre_data") or {}).get("tyre_age_laps")
                if isinstance(parsed.get("tyre_data"), dict)
                else None
            ),
            "fuel_kg": _float((parsed.get("fuel") or {}).get("in_tank") if isinstance(parsed.get("fuel"), dict) else None),
        }
        if game_lap is not None:
            self.first_game_lap_after_lgot = int(game_lap)
        if synthetic:
            self.synthetic_lgot_reason = reason
            if "formation_interrupted" in reason:
                self.counter_mode = "increments"
                self.anchor_game_lap = int(self.lgot_game_lap)
            logger.warning(
                "formation hold ended without LGOT session=%s reason=%s game_lap=%s safety=%s",
                self.session_uid,
                reason,
                game_lap,
                status,
            )
        _log_counter_diagnostic(self, parsed, "LGOT" if not synthetic else f"LGOT_synthetic_{reason}")

    def _green_debounced(self, status: int, parsed: dict[str, Any]) -> bool:
        if status == 0:
            self.green_status_streak += 1
            now_s = _session_time_s(parsed)
            if self.first_green_session_s is None and now_s is not None:
                self.first_green_session_s = now_s
            if self.green_status_streak >= GREEN_DEBOUNCE_PACKETS:
                return True
            if (
                self.first_green_session_s is not None
                and now_s is not None
                and (now_s - self.first_green_session_s) >= GREEN_DEBOUNCE_S
            ):
                return True
        else:
            self.green_status_streak = 0
            self.first_green_session_s = None
        return False

    def _maybe_end_hold_without_lgot(self, parsed: dict[str, Any], status: int, game_lap: Optional[int]) -> None:
        if not self.formation_seen or self.lgot_seen:
            return
        if self.pending_synthetic_reason and status != SC_FORMATION:
            self._commit_lights_out(
                parsed,
                game_lap,
                synthetic=True,
                reason=self.pending_synthetic_reason,
                status=status,
            )
            return
        if status in (SC_FULL, SC_VSC) or _has_event(parsed, "RDFL"):
            label = "red_flag" if _has_event(parsed, "RDFL") else f"safety_car_{status}"
            self._commit_lights_out(
                parsed,
                game_lap,
                synthetic=True,
                reason=f"formation_interrupted_{label}",
                status=status,
            )
            return
        if status != 0:
            return
        now_s = _session_time_s(parsed)
        if (
            self.left_formation_status_s is not None
            and now_s is not None
            and (now_s - self.left_formation_status_s) >= FORMATION_LGOT_TIMEOUT_S
        ):
            self._commit_lights_out(parsed, game_lap, synthetic=True, reason="formation_timeout", status=status)
            return
        if not self._green_debounced(status, parsed):
            return
        gl = int(game_lap) if game_lap is not None else int(self.formation_game_lap or 1)
        form_gl = int(self.formation_game_lap or gl)
        if self.last_safety_status == SC_FORMATION or self.before_lgot:
            self._commit_lights_out(parsed, game_lap, synthetic=True, reason="green_without_lgot", status=status)
            return
        if gl > form_gl:
            self._commit_lights_out(parsed, game_lap, synthetic=True, reason="green_lap_advanced_without_lgot", status=status)

    def observe_packet(self, parsed: dict[str, Any]) -> None:
        stype = _session_type(parsed)
        if stype not in RACE_SESSIONS:
            return
        status = live_status(parsed)
        game_lap = _game_lap(parsed)
        if status == SC_FORMATION:
            self.formation_seen = True
            self.passthrough = False
            if not self.lgot_seen:
                self.before_lgot = True
            if self.formation_game_lap is None and game_lap is not None:
                self.formation_game_lap = int(game_lap)
            if self.formation_started_session_s is None:
                self.formation_started_session_s = _session_time_s(parsed)
            if self.last_safety_status != SC_FORMATION:
                _log_counter_diagnostic(self, parsed, "formation_start")
        elif self.last_safety_status == SC_FORMATION and status != SC_FORMATION:
            self.left_formation_status_s = _session_time_s(parsed)

        if _event_lgot(parsed) and self.formation_seen and not self.lgot_seen:
            self.pending_synthetic_reason = None
            self._commit_lights_out(parsed, game_lap, synthetic=False, reason="LGOT", status=status)

        self._maybe_end_hold_without_lgot(parsed, status, game_lap)

        if self.lgot_seen and game_lap is not None:
            gl = int(game_lap)
            if self.first_game_lap_after_lgot is None:
                self.first_game_lap_after_lgot = gl
            elif gl > int(self.first_game_lap_after_lgot):
                self.first_game_lap_after_lgot = gl

            if self.counter_mode is None and self.lgot_game_lap is not None:
                if gl > int(self.lgot_game_lap):
                    self.counter_mode = "increments"
                    self.anchor_game_lap = int(self.lgot_game_lap)
                elif gl == int(self.lgot_game_lap) and status != SC_FORMATION:
                    self.counter_mode = "shared_one"
                    self.anchor_game_lap = int(self.lgot_game_lap)

            mapped = self.race_lap(gl)
            if mapped == 1 and not self.diag_logged_race_lap_1:
                self.diag_logged_race_lap_1 = True
                _log_counter_diagnostic(self, parsed, "race_lap_1")
            elif mapped == 2 and not self.diag_logged_race_lap_2:
                self.diag_logged_race_lap_2 = True
                _log_counter_diagnostic(self, parsed, "race_lap_2")

        self.last_safety_status = status

    def in_hold(self) -> bool:
        return not self.passthrough and self.before_lgot and not self.lgot_seen

    def race_lap(self, game_lap: Optional[int]) -> Optional[int]:
        if self.passthrough:
            return game_lap
        if self.in_hold():
            return None
        if game_lap is None:
            return None
        if not self.lgot_seen:
            return game_lap
        gl = int(game_lap)
        anchor = int(self.anchor_game_lap)
        lgot = int(self.lgot_game_lap or anchor)
        if self.counter_mode == "increments":
            if gl <= lgot:
                return None
            return gl - lgot
        if self.counter_mode == "shared_one":
            mapped = gl - lgot + 1
            return mapped if mapped >= 1 else 1
        if gl > lgot:
            return gl - lgot
        return None


class FormationHoldRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[int, SessionFormation] = {}

    def reset(self, session_uid: Optional[int] = None) -> None:
        with self._lock:
            if session_uid is None:
                self._sessions.clear()
                return
            self._sessions.pop(int(session_uid), None)

    def observe(self, parsed: dict[str, Any]) -> SessionFormation:
        uid = _int(parsed.get("session_uid"))
        if uid is None or uid == 0:
            return SessionFormation(0)
        with self._lock:
            state = self._sessions.get(uid)
            if state is None:
                state = SessionFormation(session_uid=uid)
                self._sessions[uid] = state
            state.observe_packet(parsed)
            return state

    def session(self, session_uid: int) -> Optional[SessionFormation]:
        with self._lock:
            return self._sessions.get(int(session_uid))

    def apply_parsed(self, parsed: dict[str, Any]) -> dict[str, Any]:
        """Return a shallow-adjusted parse dict with race lap fields remapped."""
        state = self.observe(parsed)
        out = dict(parsed)
        game_lap = _game_lap(parsed)
        if game_lap is not None:
            out["_game_lap_raw"] = int(game_lap)
        race_lap = state.race_lap(game_lap)
        pre_race = (
            not state.passthrough
            and game_lap is not None
            and race_lap is None
        )
        if state.in_hold() or pre_race:
            out["_formation_hold"] = True
            return out
        out["_formation_hold"] = False
        if state.passthrough or race_lap is None:
            return out
        if game_lap is not None and race_lap != game_lap:
            lap = dict(out.get("lap") or {})
            rs = dict(out.get("race_state") or {})
            lap["current_lap_num"] = int(race_lap)
            rs["lap_number"] = int(race_lap)
            out["lap"] = lap
            out["race_state"] = rs
        return out

    def lights_out_snapshot(self, session_uid: int) -> dict[str, Any]:
        state = self.session(int(session_uid))
        if state is None:
            return {}
        return dict(state.lights_snapshot)

    def filter_pg_rows(
        self, parsed: dict[str, Any], rows: list[tuple[str, dict[str, Any]]]
    ) -> list[tuple[str, dict[str, Any]]]:
        state = self.observe(parsed)
        if state.in_hold():
            return [(t, r) for t, r in rows if t not in _LAP_TABLES]
        game_lap = _game_lap(parsed)
        race_lap = state.race_lap(game_lap)
        if state.passthrough:
            return rows
        if game_lap is not None and race_lap is None:
            return [(t, r) for t, r in rows if t not in _LAP_TABLES]
        adjusted: list[tuple[str, dict[str, Any]]] = []
        for table, row in rows:
            if table not in _LAP_TABLES:
                adjusted.append((table, row))
                continue
            new_row = dict(row)
            if new_row.get("lap_number") is not None and race_lap is not None:
                new_row["lap_number"] = int(race_lap)
            adjusted.append((table, new_row))
        return adjusted


REGISTRY = FormationHoldRegistry()


def _lifecycle_phase(telemetry: Mapping[str, Any]) -> Optional[str]:
    block = telemetry.get("session_lifecycle")
    if not isinstance(block, dict):
        return None
    phase = block.get("phase")
    if isinstance(phase, str) and phase:
        return phase
    return None


def pre_race_start_cue_hold(telemetry: Optional[dict[str, Any]]) -> bool:
    """True while the grid is waiting on formation or lights out.

    Does not block ``first_green`` after LGOT in a no-formation race, even when the
    lifecycle phase is still ``live_confirmed``.
    """
    if not isinstance(telemetry, dict):
        return False
    if in_formation_hold(telemetry):
        return True
    phase = _lifecycle_phase(telemetry)
    if phase in ("pre_race_provisional", "live_unconfirmed"):
        return True
    uid = _int(telemetry.get("session_uid"))
    state = REGISTRY.session(uid) if uid is not None else None
    if state is not None and not state.passthrough and not state.lgot_seen:
        return True
    if phase != "live_confirmed":
        return False
    if _event_lgot(telemetry) or (state is not None and state.lgot_seen):
        return False
    game_lap = _game_lap(telemetry)
    if game_lap is not None and game_lap > 1:
        return False
    if _safety_status(telemetry) == SC_FORMATION:
        return True
    if state is not None and state.formation_seen:
        return True
    life = telemetry.get("session_lifecycle")
    if isinstance(life, dict) and life.get("operational_promoted") is False:
        return True
    return False


def in_formation_hold(telemetry: Optional[dict[str, Any]]) -> bool:
    if not isinstance(telemetry, dict):
        return False
    uid = _int(telemetry.get("session_uid"))
    if uid is None:
        return bool(telemetry.get("_formation_hold"))
    state = REGISTRY.session(uid)
    if state is not None:
        if state.in_hold():
            return True
        if not state.passthrough:
            game_lap = _game_lap(telemetry)
            if game_lap is not None and state.race_lap(game_lap) is None:
                return True
    return bool(telemetry.get("_formation_hold"))


def effective_live_race_lap(telemetry: Optional[dict[str, Any]]) -> Optional[int]:
    """Race lap in progress for radio and pacing; None during formation hold."""
    if not isinstance(telemetry, dict):
        return None
    if in_formation_hold(telemetry):
        return None
    uid = _int(telemetry.get("session_uid"))
    game_lap = _game_lap(telemetry)
    if uid is not None:
        state = REGISTRY.session(uid)
        if state is not None:
            mapped = state.race_lap(game_lap)
            if mapped is not None:
                return mapped
    lap = telemetry.get("lap") if isinstance(telemetry.get("lap"), dict) else {}
    rs = telemetry.get("race_state") if isinstance(telemetry.get("race_state"), dict) else {}
    for v in (lap.get("current_lap_num"), rs.get("lap_number")):
        n = _int(v)
        if n is not None and n >= 1:
            return n
    return None