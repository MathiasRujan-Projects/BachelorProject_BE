"""Per-car lap tyre start age for UserDB race_laps (live UDP path)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional


@dataclass
class _CarTyreState:
    live_lap: int = 0
    start_age: Optional[int] = None
    start_actual: Optional[int] = None
    start_visual: Optional[int] = None
    last_completed: int = 0


class LapTyreTracker:
    def __init__(self) -> None:
        self._by_car: dict[tuple[str, int], _CarTyreState] = {}

    def _state(self, session_id: str, car_idx: int) -> _CarTyreState:
        key = (session_id, int(car_idx))
        st = self._by_car.get(key)
        if st is None:
            st = _CarTyreState()
            self._by_car[key] = st
        return st

    @staticmethod
    def _compound_for(parsed: dict[str, Any], car_idx: int) -> dict[str, Any]:
        for entry in parsed.get("cars_compounds") or []:
            if isinstance(entry, dict) and int(entry.get("index", -1)) == int(car_idx):
                return entry
        return {}

    @staticmethod
    def _player_tyre_patch(parsed: dict[str, Any], player_idx: int) -> dict[str, Any]:
        patch: dict[str, Any] = {}
        td = parsed.get("tyre_data")
        if isinstance(td, dict):
            patch.update(td)
        ts = parsed.get("tyre_status")
        if isinstance(ts, dict):
            patch.update(ts)
        comp = LapTyreTracker._compound_for(parsed, player_idx)
        if comp.get("tyres_age_laps") is not None:
            patch.setdefault("tyre_age_laps", comp.get("tyres_age_laps"))
        if comp.get("tyre_compound_actual") is not None:
            patch.setdefault("tyre_compound_actual", comp.get("tyre_compound_actual"))
        if comp.get("tyre_compound_visual") is not None:
            patch.setdefault("tyre_compound_visual", comp.get("tyre_compound_visual"))
        return patch

    def observe_packet(self, session_id: str, player_idx: int, parsed: dict[str, Any]) -> None:
        rs = parsed.get("race_state")
        if not isinstance(rs, dict):
            return
        try:
            live_lap = int(rs.get("lap_number") or rs.get("current_lap_num") or 0)
        except (TypeError, ValueError):
            live_lap = 0
        if live_lap <= 0:
            return
        tyre = self._player_tyre_patch(parsed, player_idx)
        try:
            age = int(tyre.get("tyre_age_laps")) if tyre.get("tyre_age_laps") is not None else None
        except (TypeError, ValueError):
            age = None
        actual = tyre.get("tyre_compound_actual")
        visual = tyre.get("tyre_compound_visual")
        st = self._state(session_id, player_idx)
        if live_lap > st.live_lap:
            completed = live_lap - 1
            if completed > st.last_completed:
                st.last_completed = completed
            st.start_age = age
            st.start_actual = int(actual) if actual is not None else None
            st.start_visual = int(visual) if visual is not None else None
            st.live_lap = live_lap
        elif live_lap == st.live_lap and st.start_age is None and age is not None:
            st.start_age = age
            st.start_actual = int(actual) if actual is not None else None
            st.start_visual = int(visual) if visual is not None else None

    def enrich_lap_row(self, session_id: str, lap: dict[str, Any]) -> None:
        try:
            car_idx = int(lap.get("car_idx", -1))
            lap_no = int(lap.get("lap_number") or 0)
        except (TypeError, ValueError):
            return
        if lap_no <= 0:
            return
        st = self._by_car.get((session_id, car_idx))
        if st is None:
            return
        if lap.get("tyre_age_start") is None and st.start_age is not None and lap_no >= st.live_lap - 1:
            lap["tyre_age_start"] = st.start_age
        if lap.get("compound_actual") is None and st.start_actual is not None:
            lap["compound_actual"] = st.start_actual
        if lap.get("compound_visual") is None and st.start_visual is not None:
            lap["compound_visual"] = st.start_visual