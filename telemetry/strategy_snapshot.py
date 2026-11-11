"""Decision-time snapshot v1.

One immutable document per completed lap. Synthetic races are written to
JSONL only. The Postgres insert runs only when ``strategy_snapshot`` already
exists; this module does not create the table and does not touch other tables.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from telemetry.opponent_field import snapshot_from_telemetry
from telemetry.parser import session_uid_to_pg

SCHEMA_VERSION = "strategy_snapshot_v1"

_INSERT = """
INSERT INTO strategy_snapshot (
    session_uid, completed_lap, session_time, schema_version, provenance, payload
) VALUES (
    %(session_uid)s, %(completed_lap)s, %(session_time)s, %(schema_version)s, %(provenance)s, %(payload)s
)
ON CONFLICT (session_uid, completed_lap) DO NOTHING
"""

_FORBIDDEN = ("pit_laps", "noise", "future", "compounds_plan", "strategy")


def simulated_forecast(
    player: Mapping[str, Any],
    *,
    degradation_ms_per_lap: Optional[float] = None,
    compound_offsets: Optional[Mapping[int, float]] = None,
) -> Dict[str, Any]:
    """Pace stand-in from the calibration equations. Not a Phase 5 fit."""
    from telemetry.race_sim import (
        BASE_MS,
        COMPOUND_OFFSET_MS,
        DEGRADATION_MS_PER_LAP,
        FUEL_EFFECT_MS_PER_KG,
        PLAYER_OFFSET_MS,
    )

    age = int(player.get("tyre_age_laps") or 0)
    compound = int(player.get("compound_actual") or 17)
    fuel = float(player.get("fuel_in_tank") or 0.0)
    deg = DEGRADATION_MS_PER_LAP if degradation_ms_per_lap is None else float(degradation_ms_per_lap)
    offsets = dict(COMPOUND_OFFSET_MS if compound_offsets is None else compound_offsets)
    current = BASE_MS + PLAYER_OFFSET_MS + offsets.get(compound, 0.0) + deg * age + FUEL_EFFECT_MS_PER_KG * fuel
    fresh_compound = 18 if compound != 18 else 17
    fresh = BASE_MS + PLAYER_OFFSET_MS + offsets.get(fresh_compound, 0.0) + FUEL_EFFECT_MS_PER_KG * fuel
    return {
        "source": "simulated_calibration",
        "not_production_phase5": True,
        "current_pace_ms": int(round(current)),
        "fresh_pace_ms": int(round(fresh)),
        "fresh_compound": fresh_compound,
        "tyre_age_laps": age,
        "degradation_ms_per_lap": deg,
    }


def build_snapshot(
    observation: Mapping[str, Any],
    *,
    completed_lap: int,
    pit_loss_s: Optional[float],
    forecast: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Snapshot of what is knowable at ``completed_lap``. Ignores future keys."""
    field = snapshot_from_telemetry(observation)
    player = dict(observation.get("player") or {})
    raw_uid = observation.get("session_uid")
    try:
        stored_uid = session_uid_to_pg(int(raw_uid)) if raw_uid not in (None, "") else None
    except (TypeError, ValueError):
        stored_uid = None
    session = observation.get("session") if isinstance(observation.get("session"), Mapping) else {}
    provenance = str(observation.get("provenance") or field.get("provenance") or "live")
    opponents: List[Dict[str, Any]] = []
    for car in field.get("cars") or []:
        opponents.append(
            {
                "vehicle_idx": car.get("vehicle_idx"),
                "driver_id": car.get("driver_id"),
                "team_id": car.get("team_id"),
                "position": car.get("position"),
                "position_source": car.get("position_source"),
                "gap_source": car.get("gap_source"),
                "gap_usable": car.get("gap_usable"),
                "delta_to_leader_ms": car.get("delta_to_leader_ms"),
                "delta_to_car_in_front_ms": car.get("delta_to_car_in_front_ms"),
                "strategy_gap_to_leader_ms": car.get("strategy_gap_to_leader_ms"),
                "strategy_gap_to_car_in_front_ms": car.get("strategy_gap_to_car_in_front_ms"),
                "last_lap_time_ms": car.get("last_lap_time_ms"),
                "current_lap_num": car.get("current_lap_num"),
                "compound_actual": car.get("compound_actual"),
                "tyre_age_laps": car.get("tyre_age_laps"),
                "pit_status": car.get("pit_status"),
                "in_pit": car.get("in_pit"),
                "source_session_time": observation.get("cars_progress_session_time"),
                "stale": (car.get("evidence") or {}).get("progress", {}).get("category") == "stale",
                "missing": [
                    name
                    for name, present in (
                        ("last_lap_time_ms", car.get("last_lap_time_ms")),
                        ("compound_actual", car.get("compound_actual")),
                        ("tyre_age_laps", car.get("tyre_age_laps") is not None),
                        ("gap", car.get("gap_usable")),
                    )
                    if not present
                ],
            }
        )
    game_rejoin = session.get("pit_rejoin_position") if session else None
    doc = {
        "schema_version": SCHEMA_VERSION,
        "provenance": provenance,
        "session_uid": stored_uid,
        "completed_lap": int(completed_lap),
        "session_time": observation.get("session_time"),
        "track_id": session.get("track_id") if session else None,
        "track_name": session.get("track_name") if session else None,
        "total_laps": session.get("total_laps") if session else None,
        "safety_car_status": field.get("safety_car_status_name") or "none",
        "player": {
            "vehicle_idx": player.get("vehicle_idx"),
            "position": player.get("position"),
            "compound_actual": player.get("compound_actual"),
            "tyre_age_laps": player.get("tyre_age_laps"),
            "last_lap_time_ms": player.get("last_lap_time_ms"),
            "fuel_in_tank": player.get("fuel_in_tank"),
            "pit_status": player.get("pit_status"),
            "num_pit_stops": player.get("num_pit_stops"),
            "gap_to_car_in_front_ms": player.get("gap_to_car_in_front_ms"),
            "gap_source": player.get("gap_source"),
        },
        "pit_loss_s": pit_loss_s,
        "forecast": dict(forecast) if forecast else None,
        "opponents": opponents,
        "reference": {
            "pit_rejoin_position_game": game_rejoin if provenance != "synthetic" else None,
            "game_rejoin_source": None if provenance == "synthetic" or game_rejoin is None else "m_pitStopRejoinPosition",
            "note": "Synthetic races do not invent a game rejoin value.",
        },
    }
    _reject_future(doc)
    return json.loads(json.dumps(doc))


def _reject_future(doc: Mapping[str, Any]) -> None:
    blob = json.dumps(doc)
    for key in _FORBIDDEN:
        if f'"{key}"' in blob:
            raise ValueError(f"snapshot contains forbidden key {key}")


def append_jsonl(path: Path, snapshot: Mapping[str, Any]) -> bool:
    """Write the lap once. Returns False when that lap is already in the file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    key = (snapshot.get("session_uid"), snapshot.get("completed_lap"))
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if (row.get("session_uid"), row.get("completed_lap")) == key:
                return False
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(snapshot, separators=(",", ":")) + "\n")
    return True


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def write_snapshot_if_table(conn: Any, snapshot: Mapping[str, Any]) -> str:
    """Insert a live snapshot when the table exists.

    Synthetic rows are refused before any write. A missing table returns
    ``skipped_absent``. Any other database error propagates.
    """
    if snapshot.get("provenance") != "live":
        return "rejected_synthetic"
    cur = conn.cursor()
    cur.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'strategy_snapshot'"
    )
    found = cur.fetchone()
    if not found:
        return "skipped_absent"
    cur.execute(
        _INSERT,
        {
            "session_uid": snapshot["session_uid"],
            "completed_lap": snapshot["completed_lap"],
            "session_time": snapshot["session_time"],
            "schema_version": snapshot["schema_version"],
            "provenance": snapshot["provenance"],
            "payload": json.dumps(snapshot),
        },
    )
    return "inserted" if getattr(cur, "rowcount", 1) else "conflict"
