"""On-air dedupe for ``sim_alternative_loss``: stint caps and material delta.

Speech rounds alternative loss to one decimal (``p6_render``). On-air magnitude
must be at least ``F1_ENGINEER_V2_P6_SIM_MIN_MAG_S`` (default 1.0 s). Re-air only when the signed rounded loss
changes by at least ``F1_ENGINEER_V2_P6_SIM_MATERIAL_DELTA_S`` (default 0.5 s),
or on a new stint (compound change or tyre-age reset after a stop).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.p6_render import round_sim_loss_for_speech, sim_spoken_magnitude
from telemetry.engineer_v2.undercut_speech import sim_seconds_from_rows

_DEFAULT_MATERIAL_DELTA_S = 0.5
_DEFAULT_STINT_CAP = 2
_DEFAULT_MIN_MAG_S = 1.0


def _env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return max(0.0, float(raw))
    except ValueError:
        return default


def sim_material_delta_s() -> float:
    return _env_float("F1_ENGINEER_V2_P6_SIM_MATERIAL_DELTA_S", _DEFAULT_MATERIAL_DELTA_S)


def sim_stint_air_cap() -> int:
    raw = (os.getenv("F1_ENGINEER_V2_P6_SIM_STINT_CAP") or "").strip()
    if not raw:
        return _DEFAULT_STINT_CAP
    try:
        return max(1, int(float(raw)))
    except ValueError:
        return _DEFAULT_STINT_CAP


def sim_min_magnitude_s() -> float:
    return _env_float("F1_ENGINEER_V2_P6_SIM_MIN_MAG_S", _DEFAULT_MIN_MAG_S)


def _compound_key(facts: RaceFacts) -> str:
    compound = facts.tyre_compound
    if compound is not None and compound.value is not None:
        return str(compound.value).strip().lower() or "unknown"
    return "unknown"


def _tyre_age_laps(facts: RaceFacts) -> Optional[int]:
    age = facts.tyre_age
    if age is None or age.value is None:
        return None
    try:
        return int(age.value)
    except (TypeError, ValueError):
        return None


@dataclass
class SimAlternativeAirGate:
    """Session/stint state for sim alternative on-air dedupe."""

    _session_uid: Optional[str] = None
    _compound: Optional[str] = None
    _stint_id: int = 0
    _last_age: Optional[int] = None
    _stint_air_count: int = 0
    _last_signed_rounded: Optional[float] = None
    _last_spoken: Optional[str] = None

    def reset_session(self, session_uid: Optional[str]) -> None:
        uid = str(session_uid or "").strip() or None
        if uid == self._session_uid:
            return
        self._session_uid = uid
        self._compound = None
        self._stint_id = 0
        self._last_age = None
        self._stint_air_count = 0
        self._last_signed_rounded = None
        self._last_spoken = None

    def _observe_stint(self, facts: RaceFacts) -> str:
        compound = _compound_key(facts)
        age = _tyre_age_laps(facts)
        if self._compound is None:
            self._compound = compound
        elif compound != self._compound:
            self._compound = compound
            self._stint_id += 1
            self._stint_air_count = 0
            self._last_signed_rounded = None
            self._last_spoken = None
        elif age is not None and self._last_age is not None and age < self._last_age - 1:
            self._stint_id += 1
            self._stint_air_count = 0
            self._last_signed_rounded = None
            self._last_spoken = None
        if age is not None:
            self._last_age = age
        return f"{compound}:{self._stint_id}"

    def block_reason(
        self,
        *,
        session_uid: Optional[str],
        facts: RaceFacts,
        tool_rows: Mapping[str, Any] | tuple | list,
        spoken_text: str,
    ) -> Optional[str]:
        """Return a dedupe reason, or ``None`` when sim alternative may air."""
        self.reset_session(session_uid)
        self._observe_stint(facts)
        loss, _source = sim_seconds_from_rows(tool_rows)
        if loss is None:
            return "sim_missing"
        mag = sim_spoken_magnitude(loss)
        if mag is None or mag < sim_min_magnitude_s():
            return "below_minimum"
        signed = round_sim_loss_for_speech(loss)
        normalized = " ".join(str(spoken_text or "").split()).lower()
        if self._last_signed_rounded is not None and signed == self._last_signed_rounded:
            return "repeat_magnitude"
        if self._last_spoken is not None and normalized and normalized == self._last_spoken:
            return "repeat_wording"
        if self._last_signed_rounded is not None:
            if abs(signed - self._last_signed_rounded) < sim_material_delta_s():
                return "immaterial_delta"
        if self._stint_air_count >= sim_stint_air_cap():
            return "stint_cap"
        return None

    def note_published(
        self,
        *,
        session_uid: Optional[str],
        facts: RaceFacts,
        tool_rows: Mapping[str, Any] | tuple | list,
        spoken_text: str,
    ) -> None:
        self.reset_session(session_uid)
        self._observe_stint(facts)
        loss, _ = sim_seconds_from_rows(tool_rows)
        if loss is None:
            return
        signed = round_sim_loss_for_speech(loss)
        self._last_signed_rounded = signed
        self._last_spoken = " ".join(str(spoken_text or "").split()).lower() or None
        self._stint_air_count += 1


__all__ = [
    "SimAlternativeAirGate",
    "sim_material_delta_s",
    "sim_min_magnitude_s",
    "sim_stint_air_cap",
]