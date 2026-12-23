from __future__ import annotations

import logging
import math
from collections import deque
from copy import deepcopy
from threading import Lock
from typing import Any, Dict, List

from telemetry.parser import (
    PACKET_ID_EVENT,
    PACKET_ID_FINAL_CLASSIFICATION,
    PACKET_ID_SESSION,
    empty_lap_positions,
    merge_lap_positions,
)
from telemetry.session_lifecycle import get_lifecycle, note_authoritative_udp_session, note_session_ended
from telemetry.setup_advisor import classify_frame, summarize

logger = logging.getLogger("telemetry.state")


DEFAULT_TELEMETRY: Dict[str, Any] = {
    "speed": 0,
    "throttle": 0.0,
    "brake": 0.0,
    "gear": 0,
    "session_uid": 0,
    "session_time": 0.0,
    "frame_identifier": 0,
    "overall_frame_identifier": 0,
    "tyres": {
        "surface_temp": [0, 0, 0, 0],
        "inner_temp": [0, 0, 0, 0],
        "pressure": [0.0, 0.0, 0.0, 0.0],
        "brakes_temp": [0, 0, 0, 0],
    },
    "engine_temp": 0,
    "lap": {
        "current_ms": 0,
        "last_ms": 0,
        "sector_1_ms": 0,
        "sector_2_ms": 0,
        "sector_3_ms": 0,
        "current_lap_num": 0,
        "current_sector": 0,
        "lap_distance_m": 0.0,
        "total_distance_m": 0.0,
    },
    "fuel": {
        "in_tank": 0.0,
        "capacity": 0.0,
        "remaining_laps": 0.0,
    },
    "battery": {
        "ers_store_energy": 0.0,
        "ers_store_pct": 0.0,
        "ers_deploy_mode": 0,
        "vehicle_fia_flags": -1,
        "engine_power_ice_w": 0.0,
        "engine_power_mguk_w": 0.0,
        "ers_harvested_mguk": 0.0,
        "ers_harvested_mguh": 0.0,
        "ers_deployed_this_lap": 0.0,
        "ers_harvest_limit_per_lap": None,
        "active_aero_mode": 0,
        "active_aero_available": False,
        "active_aero_activation_distance_m": 0,
        "overtake_available": False,
        "overtake_active": False,
        "overtake_activation_distance_m": 0,
        "regulations_2026": False,
        "driving_wrong_way": False,
    },
    "session": {
        "track_length_m": 0,
        "track_id": -1,
        "track_name": "Unknown",
        "total_laps": 0,
        "session_type": 0,
    },
    "position": {
        "x": 0.0,
        "z": 0.0,
    },
    "cars": [],
    "cars_progress": [],
    "cars_telemetry": [],
    "cars_telemetry_2": [],
    "cars_damage": [],
    "player_car_index": 0,
    "track_map": {
        "points": [],
        "frozen": False,
    },
    "driver_inputs": {},
    "tyre_data": {},
    "strategy_data": {},
    "race_state": {},
    "car_motion": {},
    "session_data": {},
    "events": {},
    # Last EVENTS_RECENT_MAX event packets, oldest first. "events" keeps only the newest,
    # so an SCAR / RDFL can be overwritten by a COLL or PENA before anyone reads it.
    "events_recent": [],
    "car_damage": {},
    "car_setup": {},
    "participants": [],
    "cars_compounds": [],
    "car_setup": {},
    "wheel": {},
    "session_history_by_car": {},
    "lap_positions": {"session_uid": 0, "by_lap": {}, "segments": []},
    "last_final_classification": None,
}


EVENTS_RECENT_MAX = 32
# ~20 s of Motion Ex + telemetry at 20 Hz. Used by the setup advisor only.
SETUP_SAMPLE_MAX = 400

# Merged into tyre_data above, or recorder-only (one car per packet, whole-race history).
_NOT_LIVE_STATE = frozenset(
    {"tyre_status", "tyre_wear_partial", "session_history", "final_classification", "lap_positions_segment"}
)


class TelemetryState:
    def __init__(self) -> None:
        self._lock = Lock()
        self._latest = deepcopy(DEFAULT_TELEMETRY)
        self._capture_active = False
        self._capture_samples: List[Dict[str, float]] = []
        self._last_capture_point: Dict[str, float] | None = None
        self._setup_flags: deque = deque(maxlen=SETUP_SAMPLE_MAX)
        self._setup_session: Any = None
        self._motion_ex: Dict[str, Any] = {}

    @staticmethod
    def _merge_tyre_data(existing: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(existing)
        for key, value in incoming.items():
            if value is None:
                continue
            out[key] = value
        return out

    def update(self, data: Dict[str, Any]) -> None:
        packet = data
        with self._lock:
            had_session = isinstance(data.get("session"), dict) or isinstance(data.get("session_data"), dict)
            tyre_patch: Dict[str, Any] = {}
            if "tyre_data" in data:
                tyre_patch.update(data["tyre_data"])
            ts = data.get("tyre_status")
            if isinstance(ts, dict):
                tyre_patch.update(ts)
            tw = data.get("tyre_wear_partial")
            if isinstance(tw, dict):
                tyre_patch.update(tw)

            incoming_uid = data.get("session_uid", self._latest.get("session_uid"))
            uid_changed = incoming_uid != self._latest.get("session_uid")
            event = data.get("events") if isinstance(data.get("events"), dict) else None
            flashback = isinstance(event, dict) and event.get("event_type") == "FLBK"
            # A flashback undoes laps already cached. Drop them until the game resends history
            # and lap-position segments. Do not keep the undone range.
            history_by_car = {} if uid_changed or flashback else dict(self._latest.get("session_history_by_car") or {})
            sh = data.get("session_history")
            if isinstance(sh, dict) and sh.get("car_idx") is not None:
                history_by_car[int(sh["car_idx"])] = sh
            lap_store = empty_lap_positions(int(incoming_uid or 0)) if uid_changed or flashback else (
                self._latest.get("lap_positions") or empty_lap_positions(int(incoming_uid or 0))
            )
            seg = data.get("lap_positions_segment")
            if isinstance(seg, dict):
                lap_store = merge_lap_positions(lap_store, seg, int(incoming_uid or 0))
            fc = data.get("final_classification")
            last_fc = None if uid_changed else self._latest.get("last_final_classification")
            if isinstance(fc, dict):
                last_fc = fc

            data = {k: v for k, v in data.items() if k not in _NOT_LIVE_STATE}
            data = {
                **data,
                "session_history_by_car": history_by_car,
                "lap_positions": lap_store,
                "last_final_classification": last_fc,
            }
            st = data.get("session_time")
            if "cars_progress" in data:
                data["cars_progress_session_time"] = st
            if "cars_compounds" in data:
                data["cars_compounds_session_time"] = st
            if "cars_telemetry" in data:
                data["cars_telemetry_session_time"] = st
            if "cars_damage" in data:
                data["cars_damage_session_time"] = st
            if "participants" in data:
                data["participants_session_time"] = st
            if tyre_patch:
                merged = self._merge_tyre_data(self._latest.get("tyre_data") or {}, tyre_patch)
                st = data.get("session_time")
                if st is not None:
                    merged["timestamp"] = st
                data = {**data, "tyre_data": merged}

            if "battery" in data and isinstance(data["battery"], dict):
                merged_battery = {**(self._latest.get("battery") or {}), **data["battery"]}
                data = {**data, "battery": merged_battery}

            if "session" in data and isinstance(data["session"], dict):
                merged_session = {**(self._latest.get("session") or {}), **data["session"]}
                data = {**data, "session": merged_session}

            live_setup = data.get("car_setup_live")
            incoming_setup = data.get("car_setup")
            if isinstance(incoming_setup, dict) or isinstance(live_setup, dict):
                merged_setup = dict(self._latest.get("car_setup") or {})
                if isinstance(incoming_setup, dict):
                    merged_setup.update(incoming_setup)
                if isinstance(live_setup, dict):
                    merged_setup.update(live_setup)
                data = {k: v for k, v in data.items() if k != "car_setup_live"}
                data = {**data, "car_setup": merged_setup}

            incoming_event = data.get("events")
            if isinstance(incoming_event, dict) and incoming_event.get("event_type"):
                recent = list(self._latest.get("events_recent") or [])
                recent.append(deepcopy(incoming_event))
                data = {**data, "events_recent": recent[-EVENTS_RECENT_MAX:]}

            incoming_uid = data.get("session_uid", self._latest.get("session_uid"))
            if incoming_uid != self._setup_session:
                self._setup_flags.clear()
                self._setup_session = incoming_uid

            if uid_changed or flashback:
                # A new session or a flashback must not keep the previous grid.
                # The next lap-data packet fills it again, with its own clock.
                for key in (
                    "cars_progress",
                    "cars_compounds",
                    "cars_telemetry",
                    "cars_damage",
                    "cars_telemetry_2",
                    "participants",
                ):
                    if key not in data:
                        self._latest[key] = []
                for key, packet_key in (
                    ("cars_progress_session_time", "cars_progress"),
                    ("cars_compounds_session_time", "cars_compounds"),
                    ("cars_telemetry_session_time", "cars_telemetry"),
                    ("cars_damage_session_time", "cars_damage"),
                    ("participants_session_time", "participants"),
                ):
                    if packet_key not in data:
                        self._latest.pop(key, None)
            self._latest.update(data)
            try:
                from telemetry.driver_tyre_speech import (
                    clear_session_map,
                    learn_from_pit_sets,
                    learn_from_telemetry,
                )

                uid = self._latest.get("session_uid")
                if uid_changed and uid is not None:
                    clear_session_map(uid)
                if uid not in (None, "", 0) and ("tyre_data" in data or "cars_compounds" in data):
                    learn_from_telemetry(dict(self._latest), session_uid=uid)
                if uid not in (None, "", 0) and "tyre_sets" in data:
                    ts = data.get("tyre_sets")
                    sets = ts.get("sets") if isinstance(ts, dict) else None
                    if isinstance(sets, list) and sets:
                        learn_from_pit_sets(sets, session_uid=uid)
            except Exception:
                logger.debug("session tyre map update skipped", exc_info=True)
            if had_session and data.get("session_time") is not None:
                self._latest["weather_session_time"] = data.get("session_time")
            if (uid_changed or flashback) and not had_session:
                # A lap packet from a new session must not keep the previous forecast.
                session = dict(self._latest.get("session") or {})
                session.pop("weather_forecast", None)
                session.pop("forecast_accuracy", None)
                self._latest["session"] = session
                stored = dict(self._latest.get("session_data") or {})
                for key in ("weather", "track_temperature", "air_temperature"):
                    stored.pop(key, None)
                self._latest["session_data"] = stored
                self._latest.pop("weather_session_time", None)
            try:
                from telemetry.formation_hold import REGISTRY

                merged = REGISTRY.apply_parsed(dict(self._latest))
                self._latest["_formation_hold"] = bool(merged.get("_formation_hold"))
                if not merged.get("_formation_hold"):
                    for key in ("lap", "race_state"):
                        if key in merged and isinstance(merged[key], dict):
                            self._latest[key] = merged[key]
                try:
                    from telemetry.formation_prerace import DRAFT_STORE

                    from telemetry.prerace_strategy import build_prerace
                    from telemetry.strategy_model import load_prior

                    uid = self._latest.get("session_uid")
                    if uid not in (None, "", 0):
                        stamp = data.get("session_time")
                        age = 0.0 if stamp is not None else None
                        DRAFT_STORE.maybe_update(
                            dict(self._latest),
                            prior=load_prior(),
                            packet_age_s=age,
                            build=build_prerace,
                        )
                except Exception:
                    logger.exception("formation prerace draft failed")
            except Exception:
                logger.exception("formation hold update failed")
            self._record_setup_frame(data)
            position = data.get("position")
            if isinstance(position, dict):
                x = float(position.get("x", 0.0))
                z = float(position.get("z", 0.0))
                track_map = self._latest.setdefault("track_map", {})
                points = track_map.setdefault("points", [])
                is_frozen = bool(track_map.get("frozen", False))
                if not is_frozen and (
                    not points or abs(points[-1]["x"] - x) > 0.5 or abs(points[-1]["z"] - z) > 0.5
                ):
                    points.append({"x": x, "z": z})
                    # Keep a bounded path to avoid unbounded memory growth.
                    if len(points) > 2500:
                        del points[: len(points) - 2500]
                    if len(points) > 400:
                        first = points[0]
                        # Close loop detection: once we return close to start, lock map.
                        if abs(first["x"] - x) < 8.0 and abs(first["z"] - z) < 8.0:
                            track_map["frozen"] = True
            self._capture_if_needed()
        try:
            _observe_packet_identity(packet)
        except Exception:
            logger.exception("session lifecycle observation failed")

    def start_capture(self) -> None:
        with self._lock:
            self._capture_active = True
            self._capture_samples = []
            self._last_capture_point = None

    def stop_capture(self) -> List[Dict[str, float]]:
        with self._lock:
            self._capture_active = False
            return list(self._capture_samples)

    def get_capture_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "active": self._capture_active,
                "samples": len(self._capture_samples),
            }

    def _capture_if_needed(self) -> None:
        if not self._capture_active:
            return

        lap = self._latest.get("lap", {})
        session = self._latest.get("session", {})
        position = self._latest.get("position", {})
        track_length = float(session.get("track_length_m", 0) or 0)
        lap_distance = float(lap.get("lap_distance_m", 0) or 0)
        current_lap_num = int(lap.get("current_lap_num", 0) or 0)
        x = float(position.get("x", 0) or 0)
        z = float(position.get("z", 0) or 0)

        if (
            not math.isfinite(track_length)
            or not math.isfinite(lap_distance)
            or not math.isfinite(x)
            or not math.isfinite(z)
        ):
            return

        if track_length < 1000 or lap_distance < 0:
            return

        progress = (lap_distance % track_length) / track_length
        if not math.isfinite(progress):
            return
        if self._last_capture_point is not None:
            dx = x - self._last_capture_point["x"]
            dz = z - self._last_capture_point["z"]
            if (dx * dx + dz * dz) < 1.0:
                return

        point = {"progress": progress, "x": x, "z": z, "lap_num": current_lap_num}
        self._capture_samples.append(point)
        self._last_capture_point = point

    def _record_setup_frame(self, data: Dict[str, Any]) -> None:
        """Classify this tick when both driver inputs and Motion Ex wheel slip are present."""
        if "driver_inputs" not in data and "wheel" not in data:
            return
        di = data.get("driver_inputs") if isinstance(data.get("driver_inputs"), dict) else self._latest.get("driver_inputs")
        wheel = data.get("wheel") if isinstance(data.get("wheel"), dict) else self._latest.get("wheel")
        if not isinstance(di, dict) or not isinstance(wheel, dict):
            return
        ratio = wheel.get("slip_ratio")
        if not isinstance(ratio, list) or len(ratio) < 4:
            return
        throttle = di.get("throttle")
        brake = di.get("brake")
        steer = di.get("steer")
        speed = di.get("speed", self._latest.get("speed"))
        try:
            throttle_f = float(throttle)
            brake_f = float(brake)
            steer_f = float(steer if steer is not None else 0.0)
            speed_f = float(speed)
            sr = [float(x) for x in ratio[:4]]
        except (TypeError, ValueError):
            return
        if throttle is None or brake is None or speed is None:
            return
        # F1 wheel slip is a small ratio / angle. Huge values mean a layout mismatch, not a car problem.
        if any(abs(x) > 5.0 for x in sr):
            return
        angle = wheel.get("slip_angle")
        sa = None
        if isinstance(angle, list) and len(angle) >= 4:
            try:
                sa = [float(x) for x in angle[:4]]
            except (TypeError, ValueError):
                sa = None
            if sa is not None and any(abs(x) > 5.0 for x in sa):
                sa = None
        self._setup_flags.append(classify_frame(throttle_f, brake_f, steer_f, speed_f, sr, sa))

    def note_motion_ex(self, summary: Dict[str, Any]) -> None:
        """Compact packet-13 summary for /telemetry. Not a per-packet log."""
        with self._lock:
            self._motion_ex = dict(summary)

    def get_latest(self) -> Dict[str, Any]:
        with self._lock:
            out = deepcopy(self._latest)
            out["setup_evidence"] = summarize(list(self._setup_flags))
            out["motion_ex"] = deepcopy(self._motion_ex)
        out["session_lifecycle"] = get_lifecycle().view()
        uid = out.get("session_uid")
        try:
            from telemetry.formation_prerace import DRAFT_STORE

            if uid not in (None, "", 0):
                draft_view = DRAFT_STORE.view(int(uid))
                out["prerace_draft"] = draft_view.get("draft")
                out["prerace_frozen"] = draft_view.get("frozen")
        except Exception:
            logger.exception("prerace draft view failed")
        _enrich_formation_status(out)
        return out


def _enrich_formation_status(out: dict[str, Any]) -> None:
    """Explicit formation flags for the frontend (backward compatible)."""
    try:
        from telemetry.formation_hold import in_formation_hold

        hold = in_formation_hold(out)
    except Exception:
        hold = bool(out.get("_formation_hold"))
    session = out.get("session") if isinstance(out.get("session"), dict) else {}
    session_data = out.get("session_data") if isinstance(out.get("session_data"), dict) else {}
    try:
        raw = session.get("safety_car_status")
        if raw is None:
            raw = session_data.get("safety_car_status")
        safety = int(raw or 0)
    except (TypeError, ValueError):
        safety = 0
    formation = bool(hold or safety == 3)
    out["formation_lap"] = formation
    out["in_formation_hold"] = formation
    if formation and isinstance(session, dict) and session.get("safety_car_status") is None:
        merged = dict(session)
        merged["safety_car_status"] = 3
        out["session"] = merged


def _observe_packet_identity(data: Dict[str, Any]) -> None:
    """Session packets identify the circuit. Other packets do not.

    A lap or telemetry packet can carry a session_uid before the circuit is
    known. Those are ignored here so a menu, or a zeroed header, cannot invent
    a track. Final classification and SEND close a session that was already seen.
    """
    if not isinstance(data, dict):
        return
    try:
        packet_id = int(data.get("packet_id"))
    except (TypeError, ValueError):
        return
    uid = data.get("session_uid")
    if packet_id == PACKET_ID_FINAL_CLASSIFICATION:
        note_session_ended(uid, reason="final_classification")
        return
    if packet_id == PACKET_ID_EVENT:
        event = data.get("events") if isinstance(data.get("events"), dict) else {}
        if event.get("event_type") == "SEND":
            note_session_ended(uid, reason="session_ended")
        return
    if packet_id != PACKET_ID_SESSION:
        return
    session = data.get("session") if isinstance(data.get("session"), dict) else {}
    session_data = data.get("session_data") if isinstance(data.get("session_data"), dict) else {}
    track_id = session_data.get("track_id", session.get("track_id"))
    note_authoritative_udp_session(
        uid,
        track_id,
        track_name=session.get("track_name"),
        session_type=session_data.get("session_type", session.get("session_type")),
        player_car_index=data.get("player_car_index"),
        total_laps=session_data.get("total_laps"),
    )
