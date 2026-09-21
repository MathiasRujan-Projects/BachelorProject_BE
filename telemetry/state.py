from __future__ import annotations

import math
from copy import deepcopy
from threading import Lock
from typing import Any, Dict, List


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
    "car_damage": {},
    "car_setup": {},
    "participants": [],
    "cars_compounds": [],
}


class TelemetryState:
    def __init__(self) -> None:
        self._lock = Lock()
        self._latest = deepcopy(DEFAULT_TELEMETRY)
        self._capture_active = False
        self._capture_samples: List[Dict[str, float]] = []
        self._last_capture_point: Dict[str, float] | None = None

    @staticmethod
    def _merge_tyre_data(existing: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(existing)
        for key, value in incoming.items():
            if value is None:
                continue
            out[key] = value
        return out

    def update(self, data: Dict[str, Any]) -> None:
        with self._lock:
            tyre_patch: Dict[str, Any] = {}
            if "tyre_data" in data:
                tyre_patch.update(data["tyre_data"])
            ts = data.get("tyre_status")
            if isinstance(ts, dict):
                tyre_patch.update(ts)
            tw = data.get("tyre_wear_partial")
            if isinstance(tw, dict):
                tyre_patch.update(tw)

            data = {k: v for k, v in data.items() if k not in ("tyre_status", "tyre_wear_partial")}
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

            self._latest.update(data)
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

    def get_latest(self) -> Dict[str, Any]:
        with self._lock:
            return deepcopy(self._latest)
