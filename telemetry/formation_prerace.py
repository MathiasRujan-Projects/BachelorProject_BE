"""Pre-race strategy draft built live during the formation hold."""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Optional

from telemetry.formation_hold import REGISTRY, _fitted_compound, _int, in_formation_hold
from telemetry.phase9_radio import RACE_SESSIONS
from telemetry.strategy_planner import fresh_live_spec

logger = logging.getLogger("telemetry.formation_prerace")


def _identity_ready(telemetry: dict[str, Any]) -> bool:
    session = telemetry.get("session") if isinstance(telemetry.get("session"), dict) else {}
    try:
        total = int(session.get("total_laps") or 0)
    except (TypeError, ValueError):
        total = 0
    try:
        session_type = int(session.get("session_type") or 0)
    except (TypeError, ValueError):
        session_type = 0
    compound = _fitted_compound(telemetry)
    return session_type in RACE_SESSIONS and total >= 2 and compound is not None and compound > 0


def _spec_from_live(telemetry: dict[str, Any], packet_age_s: Optional[float]) -> dict[str, Any]:
    from telemetry.prerace_strategy import live_spec

    base = live_spec(telemetry)
    tyres = telemetry.get("tyre_data") if isinstance(telemetry.get("tyre_data"), dict) else {}
    fuel = telemetry.get("fuel") if isinstance(telemetry.get("fuel"), dict) else {}
    compound = _fitted_compound(telemetry)
    if compound is not None:
        base["start_compound"] = compound
    age = _int(tyres.get("tyre_age_laps"))
    if age is not None:
        base["tyre_age"] = age
    fuel_kg = tyres.get("fuel_in_tank")  # sometimes on tyre packet
    if fuel_kg in (None, ""):
        try:
            fuel_kg = float(fuel.get("in_tank")) if fuel.get("in_tank") not in (None, "") else None
        except (TypeError, ValueError):
            fuel_kg = None
    if fuel_kg is not None:
        base["fuel_kg"] = fuel_kg
    session = telemetry.get("session") if isinstance(telemetry.get("session"), dict) else {}
    forecast = session.get("weather_forecast")
    if forecast is not None:
        base["weather_forecast"] = forecast
    spec = fresh_live_spec({**telemetry, **{"session": session}}, packet_age_s)
    if spec.get("stale"):
        return spec
    for key, value in base.items():
        if value not in (None, "", -1):
            spec[key] = value
    return spec


@dataclass
class _StoreEntry:
    compound: Optional[int] = None
    draft: Optional[dict[str, Any]] = None
    frozen: Optional[dict[str, Any]] = None
    spoke_plan: bool = False


class PreRaceDraftStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[int, _StoreEntry] = {}

    def reset(self, session_uid: Optional[int] = None) -> None:
        with self._lock:
            if session_uid is None:
                self._rows.clear()
            else:
                self._rows.pop(int(session_uid), None)

    def view(self, session_uid: int) -> dict[str, Any]:
        with self._lock:
            row = self._rows.get(int(session_uid))
            if row is None:
                return {"draft": None, "frozen": None}
            return {"draft": row.draft, "frozen": row.frozen, "spoke_plan": row.spoke_plan}

    def maybe_update(
        self,
        telemetry: dict[str, Any],
        *,
        prior: Any,
        packet_age_s: Optional[float],
        build: Any,
    ) -> Optional[dict[str, Any]]:
        uid = _int(telemetry.get("session_uid"))
        if uid is None or uid == 0:
            return None
        if not in_formation_hold(telemetry) and not _just_froze(telemetry):
            return None
        if not _identity_ready(telemetry):
            return None
        compound = _fitted_compound(telemetry)
        from telemetry.formation_hold import REGISTRY as FH

        state = FH.session(uid)
        if state is not None and state.lgot_seen:
            return self._freeze_at_lights(uid, telemetry, prior, packet_age_s, build, compound)

        spec = _spec_from_live(telemetry, packet_age_s)
        if spec.get("stale"):
            return None
        with self._lock:
            row = self._rows.setdefault(uid, _StoreEntry())
            if row.frozen is not None:
                return row.frozen
            if row.compound != compound:
                row.compound = compound
                row.draft = build(spec, prior)
            elif row.draft is None:
                row.draft = build(spec, prior)
            return row.draft

    def _freeze_at_lights(
        self,
        uid: int,
        telemetry: dict[str, Any],
        prior: Any,
        packet_age_s: Optional[float],
        build: Any,
        compound: Optional[int],
    ) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._rows.setdefault(uid, _StoreEntry())
            if row.frozen is not None:
                return row.frozen
            spec = _spec_from_live(telemetry, packet_age_s)
            if not spec.get("stale"):
                snap = REGISTRY.lights_out_snapshot(uid)
                if snap.get("compound") is not None:
                    spec["start_compound"] = snap["compound"]
                if snap.get("tyre_age") is not None:
                    spec["tyre_age"] = snap["tyre_age"]
                if snap.get("fuel_kg") is not None:
                    spec["fuel_kg"] = snap["fuel_kg"]
                spec["frozen_at_lgot"] = True
                doc = build(spec, prior)
                row.frozen = doc
                row.draft = doc
                row.compound = compound
                try:
                    from telemetry.prerace_strategy import save_snapshot

                    save_snapshot(doc)
                except Exception:
                    logger.exception("frozen prerace snapshot save failed")
            return row.frozen


def _just_froze(telemetry: dict[str, Any]) -> bool:
    uid = _int(telemetry.get("session_uid"))
    if uid is None:
        return False
    state = REGISTRY.session(uid)
    return state is not None and state.lgot_seen and not state.in_hold()


DRAFT_STORE = PreRaceDraftStore()


def plan_radio_line(document: Optional[dict[str, Any]]) -> Optional[str]:
    if not isinstance(document, dict) or document.get("status") not in ("ready", "provisional"):
        return None
    rec = document.get("recommended") if isinstance(document.get("recommended"), dict) else {}
    stops = int(rec.get("stops") or 0)
    laps = rec.get("pit_laps") or []
    if stops <= 0 or not laps:
        return None
    try:
        first = int(laps[0])
        last = int(laps[-1]) if len(laps) > 1 else first + 4
    except (TypeError, ValueError):
        return None
    window = f"laps {first} to {last}" if last != first else f"lap {first}"
    label = "one stop" if stops == 1 else f"{stops} stops"
    return f"Plan A: {label}, pit window {window}."