"""Processed lap sources for the replay harness.

Two kinds of file are loaded. A recovery fixture is the session script already
used by ``tests/test_session_recovery.py`` (an object with a ``steps`` list).
A synthetic Catalunya race is one JSONL file under
``models/phase6/synthetic_race_barcelona/v1`` or ``v2``. Each line is one
stored lap. The loader labels that file ``synthetic``. It is not a UDP capture
and it is not a live session.

The loader does not open Postgres and does not invent laps that are not in
the file.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from telemetry.decision_engine import GapContext
from telemetry.decision_replay import load_recovery_fixture
from telemetry.parser import session_uid_to_api_str, session_uid_to_pg
from telemetry.race_state import LapSnapshot

_INT_FIELDS = frozenset(
    {
        "session_uid",
        "vehicle_idx",
        "lap_number",
        "lap_time_ms",
        "compound_at_start",
        "tyre_age_at_start",
        "stint_id",
        "lap_in_stint",
        "start_position",
        "end_position",
        "positions_gained",
        "weather",
        "track_temperature",
        "air_temperature",
        "delta_previous_lap_ms",
        "max_sector_flag",
    }
)

# Names the parser already maps. Used only so a stored track name can be
# shown on a telemetry dict. Unknown names are left without a track id.
_TRACK_IDS = {
    "Catalunya": 4,
    "Austria": 17,
    "Singapore": 12,
    "Melbourne": 0,
    "Silverstone": 7,
    "Spa": 10,
    "Monza": 11,
    "Texas": 15,
    "Baku (Azerbaijan)": 20,
    "Madrid": 30,
}


def backend_root() -> Path:
    """Repository root that contains ``telemetry`` and ``models``."""
    return Path(__file__).resolve().parents[2]


def resolve_source(path: str | Path) -> Path:
    """Absolute path. Relative paths are rooted at the repository."""
    candidate = Path(path)
    if candidate.is_absolute():
        return candidate
    return backend_root() / candidate


def unsigned_session_uid(value: int) -> int:
    """Wire uint64 for a signed or unsigned session id stored in a file."""
    text = session_uid_to_api_str(int(value))
    return int(text)


def signed_session_uid(value: int) -> int:
    """Postgres BIGINT form. The same 64-bit identity the lap rows use."""
    return session_uid_to_pg(int(value))


@dataclass
class ProcessedSource:
    """One processed scenario input.

    ``synthetic`` is true for the phase6 JSONL races. Recovery fixtures are
    derived slices of a recorded session and stay ``synthetic`` false.
    ``label`` is the short honesty tag (``synthetic`` or ``derived fixture``).
    """

    kind: str
    synthetic: bool
    label: str
    path: str
    notes: str
    session_uid: int | None = None
    session_uid_unsigned: int | None = None
    vehicle_idx: int | None = None
    track: str | None = None
    total_laps: int | None = None
    version: str | None = None
    laps_in_file: int = 0
    snapshots: tuple[LapSnapshot, ...] = ()
    gaps: dict[int, GapContext] = field(default_factory=dict)
    telemetry_by_lap: dict[int, dict[str, Any]] = field(default_factory=dict)
    recovery: dict[str, Any] | None = None

    def limited(self, through_lap: int | None) -> ProcessedSource:
        """Same source, keeping laps up to ``through_lap`` inclusive."""
        if through_lap is None:
            return self
        limit = int(through_lap)
        snaps = tuple(s for s in self.snapshots if s.lap_number <= limit)
        return ProcessedSource(
            kind=self.kind,
            synthetic=self.synthetic,
            label=self.label,
            path=self.path,
            notes=self.notes,
            session_uid=self.session_uid,
            session_uid_unsigned=self.session_uid_unsigned,
            vehicle_idx=self.vehicle_idx,
            track=self.track,
            total_laps=self.total_laps,
            version=self.version,
            laps_in_file=self.laps_in_file,
            snapshots=snaps,
            gaps={lap: gap for lap, gap in self.gaps.items() if lap <= limit},
            telemetry_by_lap={
                lap: row for lap, row in self.telemetry_by_lap.items() if lap <= limit
            },
            recovery=self.recovery,
        )


def _version_of(path: Path) -> str | None:
    parts = path.parts
    if "v1" in parts:
        return "v1"
    if "v2" in parts:
        return "v2"
    return None


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip():
        return int(value.strip())
    return None


def snapshot_from_jsonl_row(row: dict[str, Any]) -> LapSnapshot:
    """One JSONL object to a ``LapSnapshot``. Extra keys are ignored."""
    if not isinstance(row, dict) or "lap_number" not in row:
        raise ValueError("synthetic race row needs lap_number")
    kwargs: dict[str, Any] = {}
    for name in LapSnapshot.__dataclass_fields__:
        if name not in row or row[name] is None:
            continue
        value = row[name]
        if name in _INT_FIELDS:
            coerced = _as_int(value)
            if coerced is None:
                continue
            value = coerced
        kwargs[name] = value
    if "session_uid" not in kwargs:
        raise ValueError("synthetic race row needs session_uid")
    return LapSnapshot(**kwargs)


def _positive(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number <= 0:
        return None
    return number


def telemetry_for_row(row: dict[str, Any], *, total_laps: int | None) -> dict[str, Any]:
    """Live-poll shaped dict for one stored lap.

    Gaps come from the row. ``session_type`` 15 is the game's Race type; the
    JSONL does not store a session type. ``is_sc`` and ``had_safety_car`` stay
    on the lap row and are not turned into a safety-car transition. The file
    has no session clock, so ``session_time`` is omitted.
    """
    uid = _as_int(row.get("session_uid"))
    vid = _as_int(row.get("vehicle_idx")) or 0
    lap = _as_int(row.get("lap_number")) or 0
    position = _as_int(row.get("end_position")) or _as_int(row.get("start_position")) or 1
    track = row.get("track") if isinstance(row.get("track"), str) else None
    ahead = _positive(row.get("gap_ahead_ms"))
    behind = _positive(row.get("gap_behind_ms"))
    leader = _positive(row.get("gap_leader_ms"))
    cars: list[dict[str, Any]] = [
        {
            "index": vid,
            "position": position,
            "delta_to_car_in_front_ms": ahead,
            "delta_to_leader_ms": leader,
            "current_lap_num": lap + 1,
            "last_lap_time_ms": _as_int(row.get("lap_time_ms")),
            "result_status": 2,
        }
    ]
    if behind is not None and position < 22:
        cars.append(
            {
                "index": vid + 1,
                "position": position + 1,
                "delta_to_car_in_front_ms": behind,
                "current_lap_num": lap + 1,
                "result_status": 2,
            }
        )
    session: dict[str, Any] = {
        "track_name": track,
        "total_laps": total_laps,
        "session_type": 15,
        "safety_car_status": 0,
    }
    track_id = _TRACK_IDS.get(track or "")
    if track_id is not None:
        session["track_id"] = track_id
    return {
        "session_uid": uid,
        "player_car_index": vid,
        "lap": {"current_lap_num": lap + 1, "car_position": position},
        "session": session,
        "session_data": {
            "safety_car_status": 0,
            "track_id": track_id,
            "session_type": 15,
        },
        "race_state": {
            "lap_number": lap,
            "position": position,
            "pit_status": 1 if row.get("pit_this_lap") else 0,
        },
        "cars_progress": cars,
        "events_recent": [],
        "car_damage": {},
        "fuel": {"in_tank": row.get("fuel_at_end_kg")},
        "tyre_data": {"tyre_age_laps": row.get("tyre_age_at_start")},
    }


def _load_jsonl(path: Path) -> ProcessedSource:
    snapshots: list[LapSnapshot] = []
    gaps: dict[int, GapContext] = {}
    telemetry: dict[int, dict[str, Any]] = {}
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        payload = json.loads(line)
        if not isinstance(payload, dict):
            raise ValueError(f"{path} has a non-object JSONL row")
        rows.append(payload)
    total = max((_as_int(row.get("lap_number")) or 0) for row in rows) if rows else 0
    version = _version_of(path)
    for row in rows:
        snap = snapshot_from_jsonl_row(row)
        snapshots.append(snap)
        ahead = _positive(row.get("gap_ahead_ms"))
        leader = _positive(row.get("gap_leader_ms"))
        if ahead is not None or leader is not None:
            gaps[snap.lap_number] = GapContext(
                avg_delta_to_front_ms=ahead,
                avg_delta_to_leader_ms=leader,
            )
        telemetry[snap.lap_number] = telemetry_for_row(row, total_laps=total or None)
    first = rows[0] if rows else {}
    uid = _as_int(first.get("session_uid"))
    track = first.get("track") if isinstance(first.get("track"), str) else None
    version_text = version or "unversioned"
    notes = (
        f"synthetic Catalunya-style race from {path.name} ({version_text}). "
        "Phase 6 generated these laps. They are not a UDP recording and not a live session. "
        "session_type 15 (Race) is applied because the file does not store one. "
        "is_sc and had_safety_car stay on the lap and are not replayed as live safety-car events."
    )
    return ProcessedSource(
        kind="jsonl",
        synthetic=True,
        label="synthetic",
        path=str(path),
        notes=notes,
        session_uid=signed_session_uid(uid) if uid is not None else None,
        session_uid_unsigned=unsigned_session_uid(uid) if uid is not None else None,
        vehicle_idx=_as_int(first.get("vehicle_idx")),
        track=track,
        total_laps=total or None,
        version=version,
        laps_in_file=len(snapshots),
        snapshots=tuple(snapshots),
        gaps=gaps,
        telemetry_by_lap=telemetry,
    )


def _load_recovery(path: Path) -> ProcessedSource:
    script = load_recovery_fixture(path)
    uid = _as_int(script.get("session_uid"))
    notes = (
        "derived fixture. "
        + str(script.get("derived_from") or "session-recovery script with a steps list")
    )
    return ProcessedSource(
        kind="recovery",
        synthetic=False,
        label="derived fixture",
        path=str(path),
        notes=notes,
        session_uid=signed_session_uid(uid) if uid is not None else None,
        session_uid_unsigned=unsigned_session_uid(uid) if uid is not None else None,
        vehicle_idx=_as_int(script.get("vehicle_idx")),
        track=script.get("track") if isinstance(script.get("track"), str) else None,
        total_laps=_as_int(script.get("total_laps")),
        version=None,
        laps_in_file=0,
        recovery=script,
    )


def load_processed(path: str | Path) -> ProcessedSource:
    """Load a recovery fixture or a phase6 synthetic JSONL race.

    ``.jsonl`` files are the synthetic loader. A JSON object with ``steps`` is
    a recovery fixture. Anything else raises ``ValueError``.
    """
    source = resolve_source(path)
    if not source.is_file():
        raise FileNotFoundError(f"processed source not found: {source}")
    if source.suffix == ".jsonl":
        return _load_jsonl(source)
    text = source.read_text(encoding="utf-8")
    if text.lstrip().startswith("{"):
        payload = json.loads(text)
        if isinstance(payload, dict) and isinstance(payload.get("steps"), list):
            return _load_recovery(source)
    raise ValueError(f"unsupported processed source: {source}")
