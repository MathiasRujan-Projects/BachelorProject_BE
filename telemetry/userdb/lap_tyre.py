"""Per-car lap tyre start age for UserDB race_laps (live UDP path)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class _CarTyreState:
    live_lap: int = 0
    lap_start_ages: dict[int, int] = field(default_factory=dict)
    lap_start_actual: dict[int, int] = field(default_factory=dict)
    lap_start_visual: dict[int, int] = field(default_factory=dict)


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

    def _record_lap_start(self, st: _CarTyreState, lap: int, age: Optional[int], actual: Any, visual: Any) -> None:
        if lap <= 0:
            return
        if age is not None and lap not in st.lap_start_ages:
            st.lap_start_ages[lap] = age
        if actual is not None and lap not in st.lap_start_actual:
            st.lap_start_actual[lap] = int(actual)
        if visual is not None and lap not in st.lap_start_visual:
            st.lap_start_visual[lap] = int(visual)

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
            st.live_lap = live_lap
        self._record_lap_start(st, live_lap, age, actual, visual)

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
        if lap.get("tyre_age_start") is None and lap_no in st.lap_start_ages:
            lap["tyre_age_start"] = st.lap_start_ages[lap_no]
        if lap.get("compound_actual") is None and lap_no in st.lap_start_actual:
            lap["compound_actual"] = st.lap_start_actual[lap_no]
        if lap.get("compound_visual") is None and lap_no in st.lap_start_visual:
            lap["compound_visual"] = st.lap_start_visual[lap_no]