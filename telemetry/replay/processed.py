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

import gzip
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from telemetry.decision_engine import GapContext
from telemetry.decision_replay import load_recovery_fixture
from telemetry.feature_validator import row_from_sql
from telemetry.parser import TRACK_ID_TO_NAME, session_uid_to_api_str, session_uid_to_pg
from telemetry.race_state import LapSnapshot, mark_standing_starts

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
    "Miami": 30,
    "Madrid": 42,
    "Monaco": 5,
    "Suzuka": 13,
}
_TRACK_ID_TO_NAME = {track_id: name for name, track_id in _TRACK_IDS.items()}

REAL_PROCESSED_LABEL = "REAL_PROCESSED"
REAL_PROCESSED_FIXTURE_KIND = "real_processed_fixture"
_EXPORT_RACE_CONTROL = frozenset({"RDFL", "LGOT", "SCAR", "CHQF", "SEND", "SSTA"})
_EXPORT_LAP_COLUMNS = (
    "lap_id",
    "session_uid",
    "vehicle_idx",
    "lap_number",
    "lap_time_ms",
    "is_outlap",
    "is_inlap",
    "is_valid",
    "compound_at_start",
    "tyre_age_at_start",
    "fuel_at_start_kg",
    "session_time_start",
    "session_time_end",
)
_EXPORT_FEATURE_COLUMNS = (
    "delta_previous_lap_ms",
    "rolling_mean_3_lap_ms",
    "rolling_median_3_lap_ms",
    "rolling_mean_5_lap_ms",
    "pace_delta_from_stint_baseline_ms",
    "stint_id",
    "lap_in_stint",
    "tyre_wear_avg_start",
    "tyre_wear_avg_end",
    "tyre_wear_delta_avg",
    "fuel_at_end_kg",
    "fuel_consumed_kg",
    "ers_deployed_total_j",
    "ers_harvested_total_j",
    "avg_g_force_lat",
    "max_g_force_lat",
    "avg_g_force_long",
    "min_g_force_long",
    "max_yaw_rate",
    "total_damage_delta",
    "any_tyre_damage_increase",
    "start_position",
    "end_position",
    "positions_gained",
    "pit_this_lap",
    "had_safety_car",
    "max_sector_flag",
    "pct_full_throttle",
    "pct_heavy_brake",
    "pct_coasting",
    "pct_drs_open",
    "weather",
    "track_temperature",
    "air_temperature",
    "avg_speed_kmh",
    "max_speed_kmh",
    "avg_delta_to_front_ms",
    "avg_delta_to_leader_ms",
)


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


def _export_table_rows(folder: Path, table: str) -> list[dict[str, Any]]:
    path = folder / "tables" / f"public.{table}.jsonl.gz"
    if not path.is_file():
        return []
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line)["row"] for line in handle if line.strip()]


def _track_name_for_export(session: dict[str, Any]) -> str:
    track_id = session.get("track_id")
    if track_id is not None:
        tid = int(track_id)
        named = TRACK_ID_TO_NAME.get(tid) or _TRACK_ID_TO_NAME.get(tid)
        if named and named != "Unknown":
            return named
    raise ValueError(f"export session track_id {track_id!r} has no parser track name")


def build_real_processed_fixture(
    export_dir: str | Path,
    *,
    track: str | None = None,
    first_lap: int | None = None,
    last_lap: int | None = None,
    source_note: str = "",
) -> dict[str, Any]:
    """Build a REAL_PROCESSED fixture dict from one ``export_db`` session folder."""
    folder = Path(export_dir)
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    if meta.get("fidelity") != "processed" or meta.get("synthetic") is not False:
        raise ValueError(f"{folder} is not a processed, non-synthetic export")
    session_rows = _export_table_rows(folder, "session")
    if not session_rows:
        raise ValueError(f"{folder} has no session row")
    session = session_rows[0]
    track_name = track or _track_name_for_export(session)
    features = {row["lap_id"]: row for row in _export_table_rows(folder, "lap_feature")}
    laps_all = sorted(_export_table_rows(folder, "lap"), key=lambda r: (r["vehicle_idx"], r["lap_number"]))
    lo = first_lap if first_lap is not None else min(r["lap_number"] for r in laps_all)
    hi = last_lap if last_lap is not None else max(r["lap_number"] for r in laps_all)
    laps: list[dict[str, Any]] = []
    for row in laps_all:
        if not lo <= row["lap_number"] <= hi:
            continue
        feat = features.get(row["lap_id"])
        if feat is None:
            continue
        merged = {key: row.get(key) for key in _EXPORT_LAP_COLUMNS}
        merged.update({key: feat.get(key) for key in _EXPORT_FEATURE_COLUMNS})
        laps.append(merged)
    if not laps:
        raise ValueError("no laps in the requested window")
    t_lo = min(r["session_time_start"] for r in laps if r["session_time_start"] is not None)
    t_hi = max(r["session_time_end"] for r in laps if r["session_time_end"] is not None)
    events_all = _export_table_rows(folder, "session_event")
    events = [
        {
            "event_type": ev["event_type"],
            "session_time": ev["session_time"],
            "event_details": ev.get("event_details") or {},
        }
        for ev in sorted(events_all, key=lambda e: (e["session_time"], e.get("id") or 0))
        if ev["event_type"] in _EXPORT_RACE_CONTROL
    ]
    in_window = [ev for ev in events if t_lo - 1e-6 <= ev["session_time"] <= t_hi + 1e-6]
    lights_out = [ev["session_time"] for ev in events if ev["event_type"] == "LGOT"]
    status: list[list[float]] = []
    previous = None
    for row in sorted(_export_table_rows(folder, "session_condition"), key=lambda r: (r["session_time"], r.get("id") or 0)):
        value = row.get("safety_car_status")
        if value != previous:
            status.append([row["session_time"], value])
            previous = value
    status_rows = [s for s in status if t_lo - 1e-6 <= s[0] <= t_hi + 1e-6]
    return {
        "kind": REAL_PROCESSED_FIXTURE_KIND,
        "label": REAL_PROCESSED_LABEL,
        "fidelity": "processed",
        "synthetic": False,
        "provenance": {
            "session_uid": int(session["session_uid"]),
            "track": track_name,
            "track_id": session.get("track_id"),
            "lap_range": [int(lo), int(hi)],
            "laps_kept": [r["lap_number"] for r in laps],
            "export_profile": meta.get("profile"),
            "tables": [
                "public.session",
                "public.lap",
                "public.lap_feature",
                "public.session_event",
                "public.session_condition",
            ],
            "trim": (
                "lap + lap_feature columns read by feature_validator.LOAD_SQL; "
                "session_event limited to RDFL/LGOT/SCAR/CHQF/SEND/SSTA inside the lap window; "
                "session_condition reduced to safety_car_status transitions; "
                "all LGOT times kept for standing-start marking. Values are copied unchanged."
            ),
            "source": source_note or f"export_db session folder {folder.name}",
        },
        "session": {
            "session_uid": int(session["session_uid"]),
            "track_id": session.get("track_id"),
            "session_type": session.get("session_type"),
            "total_laps_configured": session.get("total_laps_configured"),
            "primary_vehicle_idx": session.get("primary_vehicle_idx"),
        },
        "laps": laps,
        "events": in_window,
        "lights_out": lights_out,
        "safety_car_status": status_rows,
        "status_before_window": next(
            (s[1] for s in reversed(status) if s[0] < t_lo),
            status[0][1] if status else 0,
        ),
    }


def _sc_status_at(fixture: dict[str, Any], t: float) -> int:
    value = int(fixture.get("status_before_window") or 0)
    window_start = min(
        lap["session_time_start"]
        for lap in fixture["laps"]
        if lap.get("session_time_start") is not None
    )
    for at, status in fixture.get("safety_car_status") or []:
        if at < window_start - 1e-6:
            continue  # pre-window samples; status_before_window is the seed
        if at <= t + 1e-6:
            value = int(status or 0)
    return value


def real_processed_fixture_to_source(fixture: dict[str, Any], *, path: str = "") -> ProcessedSource:
    """Turn a REAL_PROCESSED fixture dict into a ``ProcessedSource`` for the harness."""
    if fixture.get("kind") != REAL_PROCESSED_FIXTURE_KIND or fixture.get("label") != REAL_PROCESSED_LABEL:
        raise ValueError(f"not a {REAL_PROCESSED_LABEL} fixture")
    prov = fixture["provenance"]
    ses = fixture["session"]
    track = prov["track"]
    views = []
    for lap in fixture["laps"]:
        row = dict(lap)
        row["track"] = track
        views.append(row_from_sql(row))
    snaps = [LapSnapshot.from_view(v) for v in views]
    lap_end = {(v.session_uid, v.vehicle_idx, v.lap_number): v.session_time_end for v in views}
    lights = {int(ses["session_uid"]): [float(t) for t in fixture.get("lights_out") or []]}
    snaps = mark_standing_starts(snaps, lights, lap_end)
    snaps.sort(key=lambda s: s.lap_number)
    total = ses.get("total_laps_configured")
    gaps: dict[int, GapContext] = {}
    telemetry: dict[int, dict[str, Any]] = {}
    by_lap = {lap["lap_number"]: lap for lap in fixture["laps"]}
    events = fixture.get("events") or []
    for snap in snaps:
        lap = by_lap[snap.lap_number]
        ahead = lap.get("avg_delta_to_front_ms")
        leader = lap.get("avg_delta_to_leader_ms")
        if ahead is not None or leader is not None:
            gaps[snap.lap_number] = GapContext(avg_delta_to_front_ms=ahead, avg_delta_to_leader_ms=leader)
        poll_row = {
            "session_uid": lap["session_uid"],
            "vehicle_idx": lap["vehicle_idx"],
            "lap_number": lap["lap_number"],
            "lap_time_ms": lap["lap_time_ms"],
            "end_position": lap.get("end_position"),
            "start_position": lap.get("start_position"),
            "track": track,
            "gap_ahead_ms": ahead,
            "gap_leader_ms": leader,
            "pit_this_lap": lap.get("pit_this_lap"),
            "fuel_at_end_kg": lap.get("fuel_at_end_kg"),
            "tyre_age_at_start": lap.get("tyre_age_at_start"),
        }
        poll = telemetry_for_row(poll_row, total_laps=total)
        t0 = lap.get("session_time_start")
        t1 = lap.get("session_time_end")
        status = _sc_status_at(fixture, float(t1)) if t1 is not None else 0
        poll["session"]["safety_car_status"] = status
        poll["session_data"]["safety_car_status"] = status
        if ses.get("track_id") is not None:
            poll["session"]["track_id"] = ses["track_id"]
            poll["session_data"]["track_id"] = ses["track_id"]
        if t1 is not None:
            poll["session_time"] = float(t1)
        lap_events = [
            {
                "event_type": ev["event_type"],
                "timestamp": ev["session_time"],
                "event_details": ev["event_details"],
            }
            for ev in events
            if t0 is not None
            and t1 is not None
            and float(t0) - 1e-6 <= ev["session_time"] <= float(t1) + 1e-6
        ]
        poll["events_recent"] = lap_events
        telemetry[snap.lap_number] = poll
    uid = int(ses["session_uid"])
    return ProcessedSource(
        kind="jsonl",
        synthetic=False,
        label=REAL_PROCESSED_LABEL,
        path=path,
        notes=(
            f"{REAL_PROCESSED_LABEL}: decoded Postgres rows for {track} session {uid}, laps "
            f"{prov['lap_range'][0]}-{prov['lap_range'][1]}. No raw UDP, no socket, no parser. "
            "Lap-granular polls with the real race-control events of each lap."
        ),
        session_uid=signed_session_uid(uid),
        session_uid_unsigned=unsigned_session_uid(uid),
        vehicle_idx=int(fixture["laps"][0]["vehicle_idx"]),
        track=track,
        total_laps=int(total) if total is not None else None,
        version=None,
        laps_in_file=len(snaps),
        snapshots=tuple(snaps),
        gaps=gaps,
        telemetry_by_lap=telemetry,
    )


def load_processed_export(export_dir: str | Path, *, track: str | None = None) -> ProcessedSource:
    """Load a full processed ``export_db`` session folder as REAL_PROCESSED."""
    fixture = build_real_processed_fixture(export_dir, track=track)
    return real_processed_fixture_to_source(fixture, path=str(export_dir))


def load_processed(path: str | Path) -> ProcessedSource:
    """Load a recovery fixture or a phase6 synthetic JSONL race.

    ``.jsonl`` files are the synthetic loader. A JSON object with ``steps`` is
    a recovery fixture. A ``export_db`` directory (``meta.json`` + ``tables/``)
    or a REAL_PROCESSED JSON fixture is also accepted. Anything else raises
    ``ValueError``.
    """
    source = resolve_source(path)
    if source.is_dir():
        if (source / "meta.json").is_file():
            return load_processed_export(source)
        raise FileNotFoundError(f"processed export folder missing meta.json: {source}")
    if not source.is_file():
        raise FileNotFoundError(f"processed source not found: {source}")
    if source.suffix == ".jsonl":
        return _load_jsonl(source)
    text = source.read_text(encoding="utf-8")
    if text.lstrip().startswith("{"):
        payload = json.loads(text)
        if isinstance(payload, dict) and isinstance(payload.get("steps"), list):
            return _load_recovery(source)
        if (
            isinstance(payload, dict)
            and payload.get("kind") == REAL_PROCESSED_FIXTURE_KIND
            and payload.get("label") == REAL_PROCESSED_LABEL
        ):
            return real_processed_fixture_to_source(payload, path=str(source))
    raise ValueError(f"unsupported processed source: {source}")
