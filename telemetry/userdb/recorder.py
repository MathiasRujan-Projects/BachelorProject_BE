from __future__ import annotations

import atexit
import json
import logging
import os
import queue
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from telemetry.session_lifecycle import LIVE_CONFIRMED, get_lifecycle
from telemetry.userdb import config as userdb_config
from telemetry.userdb.db import apply_schema, get_user_by_username, open_connection
from telemetry.userdb.lap_tyre import LapTyreTracker
from telemetry.userdb.rows import (
    opponent_udp_rows,
    participant_car_rows,
    player_udp_row,
    summary_rows_from_parsed,
)

logger = logging.getLogger("telemetry.userdb")

_SKIP = object()


def _session_uid_aliases(session_uid: Any) -> list[str]:
    text = str(session_uid or "").strip()
    if not text:
        return []
    out = [text]
    try:
        n = int(text)
    except (TypeError, ValueError):
        return out
    if n < 0:
        unsigned = n % (1 << 64)
        alt = str(unsigned)
        if alt not in out:
            out.append(alt)
    elif n >= (1 << 63):
        signed = n - (1 << 64)
        alt = str(signed)
        if alt not in out:
            out.append(alt)
    return out

_PLAYER_INSERT_COLS = (
    "user_id",
    "session_id",
    "session_uid",
    "car_idx",
    "frame_id",
    "session_time",
    "received_at",
    "lap_number",
    "sector",
    "lap_distance",
    "total_distance",
    "current_lap_time",
    "last_lap_time",
    "delta_to_car_in_front",
    "delta_to_leader",
    "pit_status",
    "num_pit_stops",
    "penalties",
    "warnings",
    "driver_status",
    "result_status",
    "speed",
    "throttle",
    "brake",
    "steer",
    "clutch",
    "gear",
    "engine_rpm",
    "drs",
    "fuel_in_tank",
    "fuel_remaining_laps",
    "ers_energy",
    "tyre_wear_fl",
    "tyre_wear_fr",
    "tyre_wear_rl",
    "tyre_wear_rr",
    "tyre_temp_surface_fl",
    "tyre_temp_surface_fr",
    "tyre_temp_surface_rl",
    "tyre_temp_surface_rr",
    "tyre_pressure_fl",
    "tyre_pressure_fr",
    "tyre_pressure_rl",
    "tyre_pressure_rr",
    "tyre_age_laps",
    "tyre_compound_actual",
    "tyre_compound_visual",
    "front_wing_damage",
    "rear_wing_damage",
    "pos_x",
    "pos_y",
    "pos_z",
    "g_force_lat",
    "g_force_long",
    "g_force_vert",
    "position",
    "extra_json",
)

_OPPONENT_INSERT_COLS = _PLAYER_INSERT_COLS


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _insert_sql(table: str, cols: tuple[str, ...]) -> str:
    placeholders = ", ".join("?" for _ in cols)
    return f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"


_PLAYER_SQL = _insert_sql("player_udp_entries", _PLAYER_INSERT_COLS)
_OPPONENT_SQL = _insert_sql("opponent_udp_entries", _OPPONENT_INSERT_COLS)


def _row_to_tuple(row: dict[str, Any], cols: tuple[str, ...]) -> tuple[Any, ...]:
    return tuple(row.get(c) for c in cols)


@dataclass
class _RaceBinding:
    session_id: str
    session_uid: str
    player_car_idx: int


class UserdbRecorder:
    """Background writer for the per-user SQLite store."""

    def __init__(
        self,
        *,
        db_path: Path,
        user_id: str,
        username: str,
        player_every_n: int,
        opponent_every_n: int,
        queue_max: int,
        batch_ms: float,
        batch_rows: int,
        build_tag: Optional[str] = None,
        finalize_on_stop: bool = False,
    ) -> None:
        self._db_path = db_path
        self._user_id = user_id
        self._username = username
        self._player_every_n = max(1, player_every_n)
        self._opponent_every_n = max(1, opponent_every_n)
        self._batch_ms = max(5.0, batch_ms)
        self._batch_rows = max(10, batch_rows)
        self._build_tag = build_tag
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=max(100, queue_max))
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._dropped = 0
        self._conn: Optional[sqlite3.Connection] = None
        self._bindings: dict[str, _RaceBinding] = {}
        self._telemetry_shard: dict[str, dict[str, Any]] = {}
        self._lap_tyre = LapTyreTracker()
        self._pending_commit = False
        self._atexit_hooks_registered = False
        self._stopped = False
        self._finalize_on_stop = bool(finalize_on_stop)
        self._lock = threading.Lock()

    @property
    def dropped(self) -> int:
        return self._dropped

    @classmethod
    def from_env(cls) -> Optional["UserdbRecorder"]:
        if not userdb_config.userdb_enabled():
            return None
        settings = userdb_config.load_settings()
        path = settings["path"]
        try:
            conn = open_connection(path)
            apply_schema(conn)
            user = get_user_by_username(conn, settings["username"])
            if user is None:
                logger.error(
                    "F1_USERDB_ENABLED=1 but user %r is missing; run scripts/seed_user_mathias.py",
                    settings["username"],
                )
                conn.close()
                return None
            if not user.get("is_active"):
                logger.error("User %s is inactive", settings["username"])
                conn.close()
                return None
            conn.close()
        except Exception:
            logger.exception("User DB open failed for %s", path)
            return None
        return cls(
            db_path=path,
            user_id=str(user["id"]),
            username=str(user["username"]),
            player_every_n=int(settings["player_every_n"]),
            opponent_every_n=int(settings["opponent_every_n"]),
            queue_max=int(settings["queue_max"]),
            batch_ms=float(settings["batch_ms"]),
            batch_rows=int(settings["batch_rows"]),
            build_tag=settings.get("build_tag"),
            finalize_on_stop=True,
        )

    def start(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop.clear()
        try:
            self._conn = open_connection(self._db_path)
            apply_schema(self._conn)
        except Exception:
            logger.exception("User DB worker could not open %s", self._db_path)
            self._conn = None
        from telemetry.userdb.hooks import register_recorder

        register_recorder(self)
        self._worker = threading.Thread(target=self._run_worker, daemon=True, name="userdb-recorder")
        self._worker.start()
        if not self._atexit_hooks_registered:
            atexit.register(self._atexit_stop)
            self._atexit_hooks_registered = True
        logger.info(
            "User DB recorder started (path=%s user=%s player_every_n=%s opponent_every_n=%s)",
            self._db_path,
            self._username,
            self._player_every_n,
            self._opponent_every_n,
        )

    def stop(self) -> None:
        from telemetry.userdb.hooks import register_recorder

        if self._stopped:
            return
        self._stopped = True
        register_recorder(None)
        if self._worker is None:
            return
        if self._finalize_on_stop:
            try:
                self._queue.put_nowait(("shutdown_finalize", {"reason": "process_exit"}))
            except queue.Full:
                pass
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self._stop.set()
        self._worker.join(timeout=5.0)
        self._worker = None
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
        logger.info("User DB recorder stopped (dropped=%s)", self._dropped)

    def _atexit_stop(self) -> None:
        try:
            self.stop()
        except Exception:
            logger.debug("userdb atexit stop failed", exc_info=True)

    def _finalize_all_live_sessions(self, conn: sqlite3.Connection, *, reason: str) -> None:
        rows = conn.execute(
            "SELECT session_uid FROM race_sessions WHERE user_id = ? AND outcome = 'live' AND ended_at IS NULL",
            (self._user_id,),
        ).fetchall()
        for row in rows:
            uid = str(row["session_uid"] or "")
            if not uid:
                continue
            outcome = "ended" if reason == "process_exit" else "interrupted"
            self._finalize_session(conn, uid, outcome)

    def offer(self, parsed: dict[str, Any]) -> None:
        try:
            self._queue.put_nowait(("udp", parsed))
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            self._dropped += 1
            try:
                self._queue.put_nowait(("udp", parsed))
            except queue.Full:
                self._dropped += 1

    def _on_lifecycle_event(self, event: str, payload: dict[str, Any]) -> None:
        try:
            self._queue.put_nowait((event, payload))
        except queue.Full:
            self._dropped += 1

    def offer_radio(self, entry: dict[str, Any], *, session_uid: Any) -> None:
        try:
            self._queue.put_nowait(("radio", {"entry": entry, "session_uid": session_uid}))
        except queue.Full:
            self._dropped += 1

    def offer_strategy(self, entry: dict[str, Any], *, session_uid: Any) -> None:
        try:
            self._queue.put_nowait(("strategy", {"entry": entry, "session_uid": session_uid}))
        except queue.Full:
            self._dropped += 1

    def _binding_for_uid(self, session_uid: str) -> Optional[_RaceBinding]:
        with self._lock:
            for alias in _session_uid_aliases(session_uid):
                hit = self._bindings.get(alias)
                if hit is not None:
                    return hit
            return None

    def _set_binding(self, binding: _RaceBinding) -> None:
        with self._lock:
            for alias in _session_uid_aliases(binding.session_uid):
                self._bindings[alias] = binding

    def _resolve_binding(self, conn: sqlite3.Connection, session_uid: Any) -> Optional[_RaceBinding]:
        aliases = _session_uid_aliases(session_uid)
        for alias in aliases:
            hit = self._binding_for_uid(alias)
            if hit is not None:
                return hit
        for alias in aliases:
            row = conn.execute(
                """
                SELECT id, player_car_idx
                FROM race_sessions
                WHERE user_id = ? AND session_uid = ?
                ORDER BY started_at DESC
                LIMIT 1
                """,
                (self._user_id, alias),
            ).fetchone()
            if row is None:
                continue
            binding = _RaceBinding(str(row["id"]), alias, int(row["player_car_idx"] or 0))
            self._set_binding(binding)
            return binding
        return None

    def _should_keep(self, frame_id: Any, every_n: int) -> bool:
        if every_n <= 1:
            return True
        if frame_id is None:
            return True
        try:
            fid = int(frame_id)
        except (TypeError, ValueError):
            return True
        return (fid % every_n) == 0

    def _ensure_session_row(
        self,
        conn: sqlite3.Connection,
        session_uid: str,
        *,
        track_id: Optional[int],
        track_name: Optional[str],
        session_type: Optional[int],
        player_idx: int,
        total_laps: Optional[int] = None,
    ) -> str:
        row = conn.execute(
            "SELECT id, player_car_idx, outcome, ended_at FROM race_sessions WHERE user_id = ? AND session_uid = ?",
            (self._user_id, session_uid),
        ).fetchone()
        if row is not None:
            sid = str(row["id"])
            stored_idx = int(row["player_car_idx"] or player_idx)
            if row["ended_at"] is not None or str(row["outcome"] or "") in ("ended", "interrupted"):
                conn.execute(
                    """
                    UPDATE race_sessions
                    SET outcome = 'live', ended_at = NULL,
                        track_id = COALESCE(?, track_id),
                        track_name = COALESCE(?, track_name),
                        session_type = COALESCE(?, session_type),
                        player_car_idx = ?,
                        total_laps = COALESCE(?, total_laps)
                    WHERE id = ?
                    """,
                    (track_id, track_name, session_type, player_idx, total_laps, sid),
                )
            else:
                conn.execute(
                    """
                    UPDATE race_sessions
                    SET track_id = COALESCE(?, track_id),
                        track_name = COALESCE(?, track_name),
                        session_type = COALESCE(?, session_type),
                        player_car_idx = ?,
                        total_laps = COALESCE(?, total_laps)
                    WHERE id = ?
                    """,
                    (track_id, track_name, session_type, player_idx, total_laps, sid),
                )
            conn.commit()
            self._set_binding(_RaceBinding(sid, session_uid, player_idx))
            return sid
        sid = str(uuid.uuid4())
        conn.execute(
            """
            INSERT INTO race_sessions (
                id, user_id, session_uid, track_id, track_name, session_type,
                started_at, player_car_idx, build_tag, outcome, total_laps
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sid,
                self._user_id,
                session_uid,
                track_id,
                track_name,
                session_type,
                _utc_now(),
                player_idx,
                self._build_tag,
                "live",
                total_laps,
            ),
        )
        conn.commit()
        self._set_binding(_RaceBinding(sid, session_uid, player_idx))
        return sid

    def _last_known_player_position(self, conn: sqlite3.Connection, session_id: str) -> Optional[int]:
        row = conn.execute(
            """
            SELECT position FROM player_udp_entries
            WHERE session_id = ? AND position IS NOT NULL AND position > 0
            ORDER BY session_time DESC, frame_id DESC
            LIMIT 1
            """,
            (session_id,),
        ).fetchone()
        if row is not None and row["position"] is not None:
            try:
                return int(row["position"])
            except (TypeError, ValueError):
                pass
        row = conn.execute(
            """
            SELECT position_end FROM race_laps
            WHERE session_id = ? AND position_end IS NOT NULL AND position_end > 0
            ORDER BY lap_number DESC
            LIMIT 1
            """,
            (session_id,),
        ).fetchone()
        if row is not None and row["position_end"] is not None:
            try:
                return int(row["position_end"])
            except (TypeError, ValueError):
                pass
        return None

    def _finalize_session(self, conn: sqlite3.Connection, session_uid: str, outcome: str) -> None:
        binding = self._binding_for_uid(session_uid)
        sid = binding.session_id if binding else None
        player_idx = binding.player_car_idx if binding else None
        if sid is None:
            row = conn.execute(
                "SELECT id, player_car_idx FROM race_sessions WHERE user_id = ? AND session_uid = ?",
                (self._user_id, session_uid),
            ).fetchone()
            if row is None:
                return
            sid = str(row["id"])
            try:
                player_idx = int(row["player_car_idx"] or 0)
            except (TypeError, ValueError):
                player_idx = 0
        existing = conn.execute(
            "SELECT outcome, ended_at, result_position FROM race_sessions WHERE id = ?",
            (sid,),
        ).fetchone()
        if existing is not None:
            official = (
                str(existing["outcome"] or "") == "ended"
                and existing["ended_at"] is not None
            )
            if official:
                if existing["result_position"] is None:
                    last_pos = self._last_known_player_position(conn, sid)
                    if last_pos is not None:
                        conn.execute(
                            "UPDATE race_sessions SET result_position = ? WHERE id = ?",
                            (last_pos, sid),
                        )
                        conn.commit()
                return
        last_pos = self._last_known_player_position(conn, sid)
        conn.execute(
            """
            UPDATE race_sessions
            SET ended_at = COALESCE(ended_at, ?),
                outcome = ?,
                result_position = COALESCE(result_position, ?),
                build_tag = COALESCE(build_tag, ?)
            WHERE id = ? AND outcome = 'live'
            """,
            (_utc_now(), outcome, last_pos, self._build_tag, sid),
        )
        if conn.total_changes == 0 and existing is not None and str(existing["outcome"] or "") == "live":
            conn.execute(
                """
                UPDATE race_sessions
                SET ended_at = COALESCE(ended_at, ?),
                    result_position = COALESCE(result_position, ?),
                    build_tag = COALESCE(build_tag, ?)
                WHERE id = ?
                """,
                (_utc_now(), last_pos, self._build_tag, sid),
            )
        conn.commit()

    def _handle_lifecycle(self, conn: sqlite3.Connection, event: str, payload: dict[str, Any]) -> None:
        if event == "session_confirmed":
            uid = str(payload.get("session_uid") or "")
            if not uid:
                return
            player_idx = int(payload.get("player_car_idx") or 0)
            tl = payload.get("total_laps")
            try:
                total_laps = int(tl) if tl is not None else None
            except (TypeError, ValueError):
                total_laps = None
            self._ensure_session_row(
                conn,
                uid,
                track_id=payload.get("track_id"),
                track_name=payload.get("track_name"),
                session_type=payload.get("session_type"),
                player_idx=player_idx,
                total_laps=total_laps,
            )
            self._pending_commit = True
        elif event in ("session_ended", "session_interrupted"):
            uid = str(payload.get("session_uid") or payload.get("live_session_uid") or "")
            if uid:
                outcome = "ended" if event == "session_ended" else "interrupted"
                reason = str(payload.get("reason") or "")
                if reason == "superseded_session_uid":
                    outcome = "interrupted"
                elif event == "session_interrupted" and reason in (
                    "telemetry_gap",
                    "graceful_shutdown",
                    "process_exit",
                ):
                    outcome = "ended"
                self._finalize_session(conn, uid, outcome)
            self._pending_commit = True

    def _merge_telemetry_shard(self, parsed: dict[str, Any]) -> dict[str, Any]:
        uid = parsed.get("session_uid")
        if uid is None:
            return parsed
        session_uid = str(uid)
        shard = self._telemetry_shard.setdefault(session_uid, {})
        for key in (
            "cars_progress",
            "race_state",
            "tyre_data",
            "cars_compounds",
            "tyre_status",
            "tyre_wear_partial",
            "car_damage",
            "player_car_index",
        ):
            if key in parsed and parsed[key] is not None:
                shard[key] = parsed[key]
        merged = dict(shard)
        merged.update(parsed)
        tyre_patch: dict[str, Any] = {}
        for key in ("tyre_data", "tyre_status", "tyre_wear_partial"):
            block = merged.get(key)
            if isinstance(block, dict):
                for k, v in block.items():
                    if v is not None:
                        tyre_patch[k] = v
        if tyre_patch:
            carry = dict(shard.get("_tyre_carry") or {})
            for k, v in tyre_patch.items():
                carry[k] = v
            shard["_tyre_carry"] = carry
            merged["tyre_data"] = carry
        return merged

    def _handle_udp(self, conn: sqlite3.Connection, parsed: dict[str, Any]) -> tuple[list, list, dict]:
        parsed = self._merge_telemetry_shard(parsed)
        uid = parsed.get("session_uid")
        if uid is None:
            return [], [], {}
        session_uid = str(uid)
        binding = self._binding_for_uid(session_uid)
        try:
            player_idx = int(parsed.get("player_car_index", 0))
        except (TypeError, ValueError):
            player_idx = 0
        if binding is None:
            lifecycle = get_lifecycle().view()
            if lifecycle.get("phase") == LIVE_CONFIRMED and lifecycle.get("live"):
                live = lifecycle["live"]
                if str(live.get("session_uid")) == session_uid:
                    sid = self._ensure_session_row(
                        conn,
                        session_uid,
                        track_id=live.get("track_id"),
                        track_name=live.get("track_name"),
                        session_type=live.get("session_type"),
                        player_idx=player_idx,
                    )
                    binding = _RaceBinding(sid, session_uid, player_idx)
            if binding is None:
                return [], [], {}
        session_id = binding.session_id
        if binding.player_car_idx != player_idx:
            binding = _RaceBinding(session_id, session_uid, player_idx)
            self._set_binding(binding)
            conn.execute(
                "UPDATE race_sessions SET player_car_idx = ? WHERE id = ?",
                (player_idx, session_id),
            )

        player_batch: list = []
        opponent_batch: list = []
        summary = {"laps": [], "sectors": [], "stints": [], "cars": []}

        if self._should_keep(parsed.get("frame_identifier"), self._player_every_n):
            prow = player_udp_row(parsed, user_id=self._user_id, session_id=session_id, player_idx=player_idx)
            if prow:
                player_batch.append(prow)
                try:
                    if int(prow.get("result_status") or 0) == 3:
                        pos = prow.get("position")
                        conn.execute(
                            """
                            UPDATE race_sessions
                            SET result_position = COALESCE(?, result_position),
                                ended_at = COALESCE(ended_at, ?),
                                outcome = 'ended',
                                build_tag = COALESCE(?, build_tag)
                            WHERE id = ?
                            """,
                            (pos, _utc_now(), self._build_tag, session_id),
                        )
                except (TypeError, ValueError):
                    pass

        if isinstance(parsed.get("cars_progress"), list) and self._should_keep(
            parsed.get("frame_identifier"), self._opponent_every_n
        ):
            opponent_batch.extend(
                opponent_udp_rows(parsed, user_id=self._user_id, session_id=session_id, player_idx=player_idx)
            )

        self._lap_tyre.observe_packet(session_id, player_idx, parsed)
        summary["cars"] = participant_car_rows(parsed, session_id=session_id, player_idx=player_idx)
        laps, sectors, stints = summary_rows_from_parsed(parsed, session_id=session_id, player_idx=player_idx)
        for lap in laps:
            self._lap_tyre.enrich_lap_row(session_id, lap)
        summary["laps"] = laps
        summary["sectors"] = sectors
        summary["stints"] = stints

        sd = parsed.get("session_data")
        if isinstance(sd, dict) and sd.get("total_laps") is not None:
            try:
                race_distance_laps = int(sd["total_laps"])
                conn.execute(
                    "UPDATE race_sessions SET total_laps = ? WHERE id = ?",
                    (race_distance_laps, session_id),
                )
            except (TypeError, ValueError):
                pass
        if isinstance(parsed.get("final_classification"), dict):
            fc = parsed["final_classification"]
            for car in fc.get("cars") or []:
                if int(car.get("index", -1)) == player_idx:
                    pos = car.get("position")
                    if pos is not None:
                        conn.execute(
                            "UPDATE race_sessions SET result_position = ? WHERE id = ?",
                            (int(pos), session_id),
                        )
                    break
        return player_batch, opponent_batch, summary

    def _handle_message(
        self,
        conn: sqlite3.Connection,
        table: str,
        entry: dict[str, Any],
        session_uid: Any,
    ) -> None:
        binding = self._resolve_binding(conn, session_uid)
        if binding is None:
            return
        text = str(entry.get("text") or "")
        kind = entry.get("kind")
        source = entry.get("source")
        emitted = entry.get("emitted_utc") or _utc_now()
        lap = entry.get("lap_number")
        event_id = entry.get("event_id")
        extra = {k: v for k, v in entry.items() if k not in ("text", "kind", "source", "emitted_utc")}
        conn.execute(
            f"""
            INSERT INTO {table} (session_id, user_id, emitted_at, kind, source, text, lap_number, event_id, extra_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                binding.session_id,
                self._user_id,
                emitted,
                kind,
                source,
                text,
                lap,
                event_id,
                json.dumps(extra, default=str) if extra else None,
            ),
        )
        self._pending_commit = True

    def _upsert_summaries(self, conn: sqlite3.Connection, summary: dict[str, Any]) -> None:
        for car in summary.get("cars") or []:
            conn.execute(
                """
                INSERT INTO session_cars (session_id, car_idx, driver_id, name, team_id, is_player)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, car_idx) DO UPDATE SET
                    driver_id = COALESCE(excluded.driver_id, session_cars.driver_id),
                    name = COALESCE(excluded.name, session_cars.name),
                    team_id = COALESCE(excluded.team_id, session_cars.team_id),
                    is_player = excluded.is_player
                """,
                (
                    car["session_id"],
                    car["car_idx"],
                    car.get("driver_id"),
                    car.get("name"),
                    car.get("team_id"),
                    car.get("is_player", 0),
                ),
            )
        for lap in summary.get("laps") or []:
            conn.execute(
                """
                INSERT INTO race_laps (
                    session_id, car_idx, lap_number, lap_time_ms, sector1_ms, sector2_ms, sector3_ms,
                    lap_valid_flags, position_end, compound_actual, compound_visual, tyre_age_start,
                    tyre_age_end, pitted
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, car_idx, lap_number) DO UPDATE SET
                    lap_time_ms = COALESCE(excluded.lap_time_ms, race_laps.lap_time_ms),
                    sector1_ms = COALESCE(excluded.sector1_ms, race_laps.sector1_ms),
                    sector2_ms = COALESCE(excluded.sector2_ms, race_laps.sector2_ms),
                    sector3_ms = COALESCE(excluded.sector3_ms, race_laps.sector3_ms),
                    lap_valid_flags = COALESCE(excluded.lap_valid_flags, race_laps.lap_valid_flags),
                    position_end = COALESCE(excluded.position_end, race_laps.position_end),
                    compound_actual = COALESCE(excluded.compound_actual, race_laps.compound_actual),
                    compound_visual = COALESCE(excluded.compound_visual, race_laps.compound_visual),
                    tyre_age_start = COALESCE(excluded.tyre_age_start, race_laps.tyre_age_start),
                    tyre_age_end = COALESCE(excluded.tyre_age_end, race_laps.tyre_age_end),
                    pitted = COALESCE(excluded.pitted, race_laps.pitted)
                """,
                (
                    lap["session_id"],
                    lap["car_idx"],
                    lap["lap_number"],
                    lap.get("lap_time_ms"),
                    lap.get("sector1_ms"),
                    lap.get("sector2_ms"),
                    lap.get("sector3_ms"),
                    lap.get("lap_valid_flags"),
                    lap.get("position_end"),
                    lap.get("compound_actual"),
                    lap.get("compound_visual"),
                    lap.get("tyre_age_start"),
                    lap.get("tyre_age_end"),
                    lap.get("pitted"),
                ),
            )
        for sec in summary.get("sectors") or []:
            conn.execute(
                """
                INSERT INTO race_sectors (session_id, car_idx, lap_number, sector, sector_time_ms)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(session_id, car_idx, lap_number, sector) DO UPDATE SET
                    sector_time_ms = COALESCE(excluded.sector_time_ms, race_sectors.sector_time_ms)
                """,
                (sec["session_id"], sec["car_idx"], sec["lap_number"], sec["sector"], sec["sector_time_ms"]),
            )
        for stint in summary.get("stints") or []:
            conn.execute(
                """
                INSERT INTO race_stints (session_id, car_idx, stint_idx, start_lap, end_lap, compound_actual, compound_visual, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, car_idx, stint_idx) DO UPDATE SET
                    start_lap = COALESCE(excluded.start_lap, race_stints.start_lap),
                    end_lap = excluded.end_lap,
                    compound_actual = excluded.compound_actual,
                    compound_visual = excluded.compound_visual,
                    source = excluded.source
                """,
                (
                    stint["session_id"],
                    stint["car_idx"],
                    stint["stint_idx"],
                    stint.get("start_lap"),
                    stint.get("end_lap"),
                    stint.get("compound_actual"),
                    stint.get("compound_visual"),
                    stint.get("source"),
                ),
            )

    def _flush(
        self,
        conn: sqlite3.Connection,
        players: list[dict[str, Any]],
        opponents: list[dict[str, Any]],
        summary: dict[str, Any],
    ) -> None:
        if players:
            conn.executemany(_PLAYER_SQL, [_row_to_tuple(r, _PLAYER_INSERT_COLS) for r in players])
        if opponents:
            conn.executemany(_OPPONENT_SQL, [_row_to_tuple(r, _OPPONENT_INSERT_COLS) for r in opponents])
        if summary:
            self._upsert_summaries(conn, summary)
        conn.commit()

    def _run_worker(self) -> None:
        conn = self._conn
        players: list[dict[str, Any]] = []
        opponents: list[dict[str, Any]] = []
        summary_acc: dict[str, Any] = {"laps": [], "sectors": [], "stints": [], "cars": []}
        next_flush = time.monotonic() + self._batch_ms / 1000.0

        while True:
            wait = next_flush - time.monotonic()
            timeout = min(0.25, max(0.02, wait)) if wait > 0 else 0.02
            try:
                item = self._queue.get(timeout=timeout)
            except queue.Empty:
                item = _SKIP

            if item is None:
                break

            if item is not _SKIP and conn is not None:
                kind = item[0]
                payload = item[1]
                try:
                    if kind == "udp":
                        p, o, s = self._handle_udp(conn, payload)
                        players.extend(p)
                        opponents.extend(o)
                        summary_acc["cars"].extend(s.get("cars") or [])
                        summary_acc["laps"].extend(s.get("laps") or [])
                        summary_acc["sectors"].extend(s.get("sectors") or [])
                        summary_acc["stints"].extend(s.get("stints") or [])
                    elif kind == "radio":
                        self._handle_message(conn, "radio_events", payload["entry"], payload.get("session_uid"))
                    elif kind == "strategy":
                        self._handle_message(conn, "strategy_events", payload["entry"], payload.get("session_uid"))
                    elif kind == "shutdown_finalize":
                        reason = str(payload.get("reason") or "process_exit")
                        self._finalize_all_live_sessions(conn, reason=reason)
                        self._pending_commit = True
                    elif kind.startswith("session_"):
                        self._handle_lifecycle(conn, kind, payload)
                except sqlite3.Error:
                    logger.exception("User DB write failed")
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    try:
                        conn.close()
                    except Exception:
                        pass
                    try:
                        conn = open_connection(self._db_path)
                        apply_schema(conn)
                        self._conn = conn
                    except Exception:
                        logger.exception("User DB reconnect failed")
                        conn = None
                except Exception:
                    logger.exception("User DB worker dropped item")

            now = time.monotonic()
            pending = len(players) + len(opponents)
            if conn is not None and (
                pending >= self._batch_rows or now >= next_flush or item is None or self._pending_commit
            ):
                if players or opponents or any(summary_acc.values()) or self._pending_commit:
                    try:
                        self._flush(conn, players, opponents, summary_acc)
                    except sqlite3.Error:
                        logger.exception("User DB batch flush failed")
                        try:
                            conn.rollback()
                        except Exception:
                            pass
                    players.clear()
                    opponents.clear()
                    summary_acc = {"laps": [], "sectors": [], "stints": [], "cars": []}
                    self._pending_commit = False
                next_flush = now + self._batch_ms / 1000.0

        if conn is not None and (players or opponents or any(summary_acc.values())):
            try:
                self._flush(conn, players, opponents, summary_acc)
            except sqlite3.Error:
                logger.exception("User DB final flush failed")


def create_userdb_recorder_from_env() -> Optional[UserdbRecorder]:
    rec = UserdbRecorder.from_env()
    if rec is not None:
        rec.start()
    return rec

