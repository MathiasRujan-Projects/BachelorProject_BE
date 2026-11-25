from __future__ import annotations

import sqlite3
from typing import Any, Optional


def list_sessions_for_user(
    conn: sqlite3.Connection, user_id: str, *, limit: int = 50
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, session_uid, track_name, started_at, ended_at, outcome,
               result_position, total_laps, player_car_idx
        FROM race_sessions
        WHERE user_id = ?
        ORDER BY started_at DESC
        LIMIT ?
        """,
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def get_session(conn: sqlite3.Connection, session_id: str) -> Optional[dict[str, Any]]:
    row = conn.execute("SELECT * FROM race_sessions WHERE id = ?", (session_id,)).fetchone()
    return dict(row) if row else None


def list_session_cars(conn: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT car_idx, name, team_id, is_player FROM session_cars WHERE session_id = ? ORDER BY car_idx",
        (session_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_laps(conn: sqlite3.Connection, session_id: str, *, car_idx: Optional[int] = None) -> list[dict[str, Any]]:
    if car_idx is None:
        rows = conn.execute(
            "SELECT * FROM race_laps WHERE session_id = ? ORDER BY car_idx, lap_number",
            (session_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM race_laps WHERE session_id = ? AND car_idx = ? ORDER BY lap_number",
            (session_id, car_idx),
        ).fetchall()
    return [dict(r) for r in rows]


def player_entries(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    lap_number: Optional[int] = None,
    time_min: Optional[float] = None,
    time_max: Optional[float] = None,
) -> list[dict[str, Any]]:
    clauses = ["session_id = ?"]
    params: list[Any] = [session_id]
    if lap_number is not None:
        clauses.append("lap_number = ?")
        params.append(lap_number)
    if time_min is not None:
        clauses.append("session_time >= ?")
        params.append(time_min)
    if time_max is not None:
        clauses.append("session_time <= ?")
        params.append(time_max)
    sql = "SELECT * FROM player_udp_entries WHERE " + " AND ".join(clauses) + " ORDER BY session_time"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def opponent_entries(
    conn: sqlite3.Connection,
    session_id: str,
    car_idx: int,
    *,
    lap_number: Optional[int] = None,
    time_min: Optional[float] = None,
    time_max: Optional[float] = None,
) -> list[dict[str, Any]]:
    clauses = ["session_id = ?", "car_idx = ?"]
    params: list[Any] = [session_id, car_idx]
    if lap_number is not None:
        clauses.append("lap_number = ?")
        params.append(lap_number)
    if time_min is not None:
        clauses.append("session_time >= ?")
        params.append(time_min)
    if time_max is not None:
        clauses.append("session_time <= ?")
        params.append(time_max)
    sql = "SELECT * FROM opponent_udp_entries WHERE " + " AND ".join(clauses) + " ORDER BY session_time"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]