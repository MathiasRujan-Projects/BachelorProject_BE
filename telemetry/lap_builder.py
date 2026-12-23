"""
Lap processor (PHASE 1).

Reconstructs one ``lap`` row per completed lap from Timescale hypertables.
Does not write raw telemetry, ``lap_feature``, or recommendations.

Connection: ``F1_PG_*`` in ``Backend/.env`` (psycopg3).

CLI (from the Backend directory)::

    python -m telemetry.lap_builder --session-uid 6150552979700733157
    python -m telemetry.lap_builder --all-races

Idempotency: ``INSERT … ON CONFLICT (session_uid, vehicle_idx, lap_number) DO UPDATE``.
A second run updates the same rows; it does not insert duplicates.

Heuristics (nothing is invented when the source is missing)
----------------------------------------------------------
lap_time_ms
    Time of lap L is ``last_lap_time`` on the first ``race_state`` row with
    ``lap_number = L+1`` ordered by ``session_time``, and only if
    ``last_lap_time > 500``. Otherwise NULL.

sector1_ms / sector2_ms / sector3_ms
    S1 and S2 from the last ``race_state`` row of lap L in sector 3 with both
    sector times > 0. S3 = lap_time_ms − S1 − S2. All NULL when any piece is
    missing or S3 would be ≤ 0 (and always NULL on sessions recorded before
    ``race_state.sector*_time_ms`` existed).

is_valid
    TRUE iff ``lap_time_ms`` is not NULL AND no ``race_state`` row of the lap
    has ``current_lap_invalid = 1`` (game track-limits / corner-cut flag).
    On sessions recorded before that column existed it degrades to
    "has a completed time".

is_outlap
    TRUE only when the previous lap for the same car exists AND
    (``pit_start`` this lap > ``pit_end`` previous, or tyre age dropped).
    FALSE otherwise (including lap 1): "not observed", not "confirmed green".
    Column is NOT NULL so NULL is impossible.

is_inlap
    TRUE if any ``pit_status <> 0`` in this lap window, or the next lap's
    ``pit_start`` is greater than this lap's ``pit_end``. FALSE otherwise.

compound_at_start / tyre_age_at_start
    First ``tyre_state`` row in ``[t_start, t_end]`` with non-null
    ``tyre_compound_actual`` (wear and compound arrive on different packets).
    Joined on ``(session_uid, vehicle_idx, session_time)``, never ``frame_id``.

fuel_at_start_kg
    First ``strategy_state.fuel_in_tank`` in the same time window.

Vehicles missing from ``session_participant`` are skipped (FK ``fk_lap_participant``).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

logger = logging.getLogger("telemetry.lap_builder")

_MIN_LAST_LAP_TIME_MS = 500

WINDOWS_SQL = """
WITH lap_win AS (
  SELECT
    vehicle_idx,
    lap_number,
    MIN(session_time) AS t_start,
    MAX(session_time) AS t_end,
    MIN(num_pit_stops) AS pit_start,
    MAX(num_pit_stops) AS pit_end,
    BOOL_OR(pit_status <> 0) AS in_pit,
    BOOL_OR(current_lap_invalid = 1) AS flagged_invalid
  FROM race_state
  WHERE session_uid = %s AND lap_number >= 1
  GROUP BY vehicle_idx, lap_number
)
SELECT
  lw.vehicle_idx,
  lw.lap_number,
  lw.t_start,
  lw.t_end,
  lw.pit_start,
  lw.pit_end,
  lw.in_pit,
  nxt.last_lap_time AS next_last_lap_time,
  cmp.compound,
  cmp.tyre_age,
  fu.fuel_kg,
  lw.flagged_invalid,
  sec.s1_ms,
  sec.s2_ms
FROM lap_win lw
LEFT JOIN LATERAL (
  SELECT sector1_time_ms AS s1_ms, sector2_time_ms AS s2_ms
  FROM race_state r
  WHERE r.session_uid = %s
    AND r.vehicle_idx = lw.vehicle_idx
    AND r.lap_number = lw.lap_number
    AND r.sector = 2
    AND r.sector1_time_ms > 0
    AND r.sector2_time_ms > 0
  ORDER BY r.session_time DESC
  LIMIT 1
) sec ON TRUE
LEFT JOIN LATERAL (
  SELECT last_lap_time
  FROM race_state r
  WHERE r.session_uid = %s
    AND r.vehicle_idx = lw.vehicle_idx
    AND r.lap_number = lw.lap_number + 1
    AND r.last_lap_time > %s
  ORDER BY r.session_time ASC
  LIMIT 1
) nxt ON TRUE
LEFT JOIN LATERAL (
  SELECT tyre_compound_actual AS compound, tyre_age_laps AS tyre_age
  FROM tyre_state ts
  WHERE ts.session_uid = %s
    AND ts.vehicle_idx = lw.vehicle_idx
    AND ts.session_time >= lw.t_start
    AND ts.session_time <= lw.t_end
    AND ts.tyre_compound_actual IS NOT NULL
  ORDER BY ts.session_time ASC
  LIMIT 1
) cmp ON TRUE
LEFT JOIN LATERAL (
  SELECT fuel_in_tank AS fuel_kg
  FROM strategy_state st
  WHERE st.session_uid = %s
    AND st.vehicle_idx = lw.vehicle_idx
    AND st.session_time >= lw.t_start
    AND st.session_time <= lw.t_end
  ORDER BY st.session_time ASC
  LIMIT 1
) fu ON TRUE
ORDER BY lw.vehicle_idx, lw.lap_number
"""

UPSERT_SQL = """
INSERT INTO lap (
    session_uid, vehicle_idx, lap_number, lap_time_ms,
    sector1_ms, sector2_ms, sector3_ms,
    is_valid, is_outlap, is_inlap,
    compound_at_start, tyre_age_at_start, fuel_at_start_kg,
    session_time_start, session_time_end
) VALUES (
    %s, %s, %s, %s,
    %s, %s, %s,
    %s, %s, %s,
    %s, %s, %s,
    %s, %s
)
ON CONFLICT (session_uid, vehicle_idx, lap_number) DO UPDATE SET
    lap_time_ms = EXCLUDED.lap_time_ms,
    sector1_ms = EXCLUDED.sector1_ms,
    sector2_ms = EXCLUDED.sector2_ms,
    sector3_ms = EXCLUDED.sector3_ms,
    is_valid = EXCLUDED.is_valid,
    is_outlap = EXCLUDED.is_outlap,
    is_inlap = EXCLUDED.is_inlap,
    compound_at_start = EXCLUDED.compound_at_start,
    tyre_age_at_start = EXCLUDED.tyre_age_at_start,
    fuel_at_start_kg = EXCLUDED.fuel_at_start_kg,
    session_time_start = EXCLUDED.session_time_start,
    session_time_end = EXCLUDED.session_time_end
RETURNING (xmax = 0) AS inserted
"""

ROSTER_SQL = """
SELECT vehicle_idx FROM session_participant WHERE session_uid = %s
"""

SESSIONS_SQL = """
SELECT DISTINCT s.session_uid
FROM session s
WHERE EXISTS (
    SELECT 1 FROM race_state r
    WHERE r.session_uid = s.session_uid AND r.lap_number >= 1
)
ORDER BY s.session_uid
"""


@dataclass(frozen=True)
class LapWindow:
    vehicle_idx: int
    lap_number: int
    t_start: Optional[float]
    t_end: Optional[float]
    pit_start: Optional[int]
    pit_end: Optional[int]
    in_pit: bool
    next_last_lap_time: Optional[int]
    compound: Optional[int]
    tyre_age: Optional[int]
    fuel_kg: Optional[float]
    flagged_invalid: Optional[bool] = None
    sector1_ms: Optional[int] = None
    sector2_ms: Optional[int] = None


@dataclass(frozen=True)
class LapRecord:
    vehicle_idx: int
    lap_number: int
    lap_time_ms: Optional[int]
    is_valid: bool
    is_outlap: bool
    is_inlap: bool
    compound_at_start: Optional[int]
    tyre_age_at_start: Optional[int]
    fuel_at_start_kg: Optional[float]
    session_time_start: Optional[float]
    session_time_end: Optional[float]
    sector1_ms: Optional[int] = None
    sector2_ms: Optional[int] = None
    sector3_ms: Optional[int] = None


def lap_sectors(
    lap_time_ms: Optional[int], s1: Optional[int], s2: Optional[int]
) -> tuple[Optional[int], Optional[int], Optional[int]]:
    """S1/S2 from the last sector-3 row of the lap; S3 = lap − S1 − S2. All NULL if inconsistent."""
    if lap_time_ms is None or not s1 or not s2 or s1 <= 0 or s2 <= 0:
        return None, None, None
    s3 = int(lap_time_ms) - int(s1) - int(s2)
    if s3 <= 0:
        return None, None, None
    return int(s1), int(s2), s3


def completed_lap_time_ms(next_last_lap_time: Optional[int]) -> Optional[int]:
    """Lap L time = last_lap_time on lap L+1, only if strictly greater than 500 ms.

    None means the official time is not in this row. This function does not
    wait. The live engineer waits a bounded number of polls, then skips.
    """
    if next_last_lap_time is None:
        return None
    try:
        ms = int(next_last_lap_time)
    except (TypeError, ValueError):
        return None
    if ms <= _MIN_LAST_LAP_TIME_MS:
        return None
    return ms


def derive_lap_records(windows: Sequence[LapWindow]) -> list[LapRecord]:
    """Apply documented flags. ``windows`` must be sorted by (vehicle_idx, lap_number)."""
    by_car: dict[int, list[LapWindow]] = {}
    for w in windows:
        by_car.setdefault(w.vehicle_idx, []).append(w)

    out: list[LapRecord] = []
    for _vid, group in by_car.items():
        group = sorted(group, key=lambda x: x.lap_number)
        for i, w in enumerate(group):
            prev = group[i - 1] if i > 0 else None
            nxt = group[i + 1] if i + 1 < len(group) else None

            is_outlap = False
            if prev is not None:
                prev_pit_end = int(prev.pit_end or 0)
                this_pit_start = int(w.pit_start or 0)
                if this_pit_start > prev_pit_end:
                    is_outlap = True
                elif (
                    w.tyre_age is not None
                    and prev.tyre_age is not None
                    and int(w.tyre_age) < int(prev.tyre_age)
                ):
                    is_outlap = True

            is_inlap = bool(w.in_pit)
            if nxt is not None:
                next_pit_start = int(nxt.pit_start or 0)
                this_pit_end = int(w.pit_end or 0)
                if next_pit_start > this_pit_end:
                    is_inlap = True

            lap_time = completed_lap_time_ms(w.next_last_lap_time)
            s1, s2, s3 = lap_sectors(lap_time, w.sector1_ms, w.sector2_ms)
            out.append(
                LapRecord(
                    vehicle_idx=int(w.vehicle_idx),
                    lap_number=int(w.lap_number),
                    lap_time_ms=lap_time,
                    # flagged_invalid is NULL on sessions recorded before the column existed.
                    is_valid=lap_time is not None and not bool(w.flagged_invalid),
                    sector1_ms=s1,
                    sector2_ms=s2,
                    sector3_ms=s3,
                    is_outlap=is_outlap,
                    is_inlap=is_inlap,
                    compound_at_start=int(w.compound) if w.compound is not None else None,
                    tyre_age_at_start=int(w.tyre_age) if w.tyre_age is not None else None,
                    fuel_at_start_kg=float(w.fuel_kg) if w.fuel_kg is not None else None,
                    session_time_start=float(w.t_start) if w.t_start is not None else None,
                    session_time_end=float(w.t_end) if w.t_end is not None else None,
                )
            )
    return out


def _validate_backend_root(root: Path) -> Path:
    resolved = root.expanduser().resolve()
    if not (resolved / "telemetry").is_dir():
        raise FileNotFoundError(f"Not a backend root (missing telemetry/): {resolved}")
    if not (resolved / "main.py").is_file():
        raise FileNotFoundError(f"Not a backend root (missing main.py): {resolved}")
    return resolved


def _package_backend_root() -> Path:
    return Path(__file__).resolve().parents[1]


def find_backend_dir() -> Path:
    """Backend repo root for models, logs, and phase-4 live JSON.

    ``F1_BACKEND_DIR`` (absolute path to the clone) wins over cwd heuristics so
    sibling ``Backend`` trees with a ``.env`` are never picked when working from
    ``Backend-build21`` without a local ``.env``.
    """
    override = os.environ.get("F1_BACKEND_DIR", "").strip()
    if override:
        return _validate_backend_root(Path(override))
    start = Path.cwd().resolve()
    candidates: list[Path] = []
    for p in [start, *start.parents]:
        if not (p / "telemetry").is_dir() or not (p / "main.py").is_file():
            continue
        candidates.append(p)
    if candidates:
        # Nearest ancestor that looks like this repo (not a sibling Backend/).
        return candidates[0]
    return _validate_backend_root(_package_backend_root())


LIVE_BACKEND_ARTIFACTS: tuple[str, ...] = (
    "models/phase5/config.json",
    "models/phase5/damage_cost.json",
    "models/phase6/pit_window/active.json",
    "models/phase9/voice_talkback_v1/pack/metadata/phase9_radio.json",
)


def missing_live_backend_artifacts(root: Optional[Path] = None) -> list[str]:
    """Relative paths missing under the backend root (empty if layout is complete)."""
    base = _validate_backend_root(root or find_backend_dir())
    missing: list[str] = []
    for rel in LIVE_BACKEND_ARTIFACTS:
        if not (base / rel).is_file():
            missing.append(rel)
    active = base / "models/phase6/pit_window/active.json"
    if active.is_file():
        try:
            version = json.loads(active.read_text(encoding="utf-8")).get("active")
        except Exception:
            version = None
        if version:
            cal = base / "models/phase6/pit_window" / str(version) / "calibration.json"
            if not cal.is_file():
                missing.append(f"models/phase6/pit_window/{version}/calibration.json")
    return missing


def assert_path_under_backend(path: Path, *, root: Optional[Path] = None) -> Path:
    base = _validate_backend_root(root or find_backend_dir())
    resolved = path.expanduser().resolve()
    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"Path {resolved} is outside backend root {base}") from exc
    return resolved


def load_pg_kwargs() -> dict[str, Any]:
    try:
        from dotenv import load_dotenv
    except ImportError:
        load_dotenv = None  # type: ignore[assignment]
    backend = find_backend_dir()
    if load_dotenv is not None:
        load_dotenv(backend / ".env")
    return {
        "host": os.getenv("F1_PG_HOST", "127.0.0.1"),
        "port": os.getenv("F1_PG_PORT", "5433"),
        "user": os.getenv("F1_PG_USER", "postgres"),
        "password": os.getenv("F1_PG_PASSWORD", "postgres"),
        "dbname": os.getenv("F1_PG_DATABASE", "telemetry"),
    }


def connect():
    import psycopg

    # autocommit so a read (e.g. list_session_uids) cannot wrap later
    # session writes in an uncommitted outer transaction that close() rolls back.
    conn = psycopg.connect(**load_pg_kwargs())
    conn.autocommit = True
    return conn


def _row_to_window(row: Sequence[Any]) -> LapWindow:
    return LapWindow(
        vehicle_idx=int(row[0]),
        lap_number=int(row[1]),
        t_start=float(row[2]) if row[2] is not None else None,
        t_end=float(row[3]) if row[3] is not None else None,
        pit_start=int(row[4]) if row[4] is not None else None,
        pit_end=int(row[5]) if row[5] is not None else None,
        in_pit=bool(row[6]),
        next_last_lap_time=int(row[7]) if row[7] is not None else None,
        compound=int(row[8]) if row[8] is not None else None,
        tyre_age=int(row[9]) if row[9] is not None else None,
        fuel_kg=float(row[10]) if row[10] is not None else None,
        flagged_invalid=bool(row[11]) if row[11] is not None else None,
        sector1_ms=int(row[12]) if row[12] is not None else None,
        sector2_ms=int(row[13]) if row[13] is not None else None,
    )


def fetch_windows(conn, session_uid: int) -> list[LapWindow]:
    params = (session_uid, session_uid, session_uid, _MIN_LAST_LAP_TIME_MS, session_uid, session_uid)
    with conn.cursor() as cur:
        cur.execute(WINDOWS_SQL, params)
        return [_row_to_window(r) for r in cur.fetchall()]


def fetch_roster(conn, session_uid: int) -> set[int]:
    with conn.cursor() as cur:
        cur.execute(ROSTER_SQL, (session_uid,))
        return {int(r[0]) for r in cur.fetchall()}


def list_session_uids(conn) -> list[int]:
    with conn.cursor() as cur:
        cur.execute(SESSIONS_SQL)
        return [int(r[0]) for r in cur.fetchall()]


def upsert_records(
    conn, session_uid: int, records: Iterable[LapRecord]
) -> dict[str, int]:
    inserted = 0
    updated = 0
    with conn.cursor() as cur:
        for rec in records:
            cur.execute(
                UPSERT_SQL,
                (
                    session_uid,
                    rec.vehicle_idx,
                    rec.lap_number,
                    rec.lap_time_ms,
                    rec.sector1_ms,
                    rec.sector2_ms,
                    rec.sector3_ms,
                    rec.is_valid,
                    rec.is_outlap,
                    rec.is_inlap,
                    rec.compound_at_start,
                    rec.tyre_age_at_start,
                    rec.fuel_at_start_kg,
                    rec.session_time_start,
                    rec.session_time_end,
                ),
            )
            flag = cur.fetchone()
            if flag and flag[0]:
                inserted += 1
            else:
                updated += 1
    return {"inserted": inserted, "updated": updated, "written": inserted + updated}


def process_session(conn, session_uid: int) -> dict[str, Any]:
    windows = fetch_windows(conn, session_uid)
    roster = fetch_roster(conn, session_uid)
    skipped_fk = 0
    kept: list[LapWindow] = []
    for w in windows:
        if w.vehicle_idx not in roster:
            skipped_fk += 1
            logger.warning(
                "skip lap session=%s vehicle=%s lap=%s: not in session_participant",
                session_uid,
                w.vehicle_idx,
                w.lap_number,
            )
            continue
        kept.append(w)

    records = derive_lap_records(kept)
    stats = upsert_records(conn, session_uid, records)
    stats.update(
        {
            "session_uid": session_uid,
            "windows": len(windows),
            "skipped_fk": skipped_fk,
            "timed": sum(1 for r in records if r.lap_time_ms is not None),
        }
    )
    return stats


def process_session_txn(session_uid: int) -> dict[str, Any]:
    conn = connect()
    try:
        with conn.transaction():
            stats = process_session(conn, session_uid)
        return stats
    except Exception:
        logger.exception("lap_builder failed for session_uid=%s; transaction rolled back", session_uid)
        raise
    finally:
        conn.close()


def process_all_races() -> list[dict[str, Any]]:
    conn = connect()
    results: list[dict[str, Any]] = []
    try:
        uids = list_session_uids(conn)
        for uid in uids:
            try:
                with conn.transaction():
                    results.append(process_session(conn, uid))
            except Exception:
                logger.exception("lap_builder failed for session_uid=%s; rolled back that session", uid)
                raise
        return results
    finally:
        conn.close()


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Rebuild lap rows from Timescale telemetry.")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--session-uid", type=int, help="Signed session_uid as stored in Postgres.")
    g.add_argument("--all-races", action="store_true", help="Process every session that has race_state laps.")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    if args.all_races:
        rows = process_all_races()
        for s in rows:
            logger.info(
                "session %s: written=%s inserted=%s updated=%s timed=%s skipped_fk=%s",
                s["session_uid"],
                s["written"],
                s["inserted"],
                s["updated"],
                s["timed"],
                s["skipped_fk"],
            )
        logger.info("sessions=%s total_written=%s", len(rows), sum(s["written"] for s in rows))
        return 0

    s = process_session_txn(args.session_uid)
    logger.info(
        "session %s: written=%s inserted=%s updated=%s timed=%s skipped_fk=%s",
        s["session_uid"],
        s["written"],
        s["inserted"],
        s["updated"],
        s["timed"],
        s["skipped_fk"],
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
