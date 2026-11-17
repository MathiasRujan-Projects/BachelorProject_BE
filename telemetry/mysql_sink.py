from __future__ import annotations

import logging
import os
import queue
import threading
from typing import Any, Dict, List, Optional, Tuple

from telemetry.parser import participant_rows_for_mysql, row_for_mysql_table

_SKIP = object()

logger = logging.getLogger("telemetry.mysql")

# Tables written at ~game tick rate; subsample with F1_MYSQL_WRITE_EVERY_N to reduce load.
_HIGH_RATE_TABLES = frozenset(
    {
        "driver_inputs",
        "tyre_data",
        "strategy_data",
        "race_state",
        "car_motion",
        "car_damage",
    }
)

_INSERT_SQL = {
    "driver_inputs": (
        "INSERT INTO driver_inputs (session_uid, session_time, frame_id, vehicle_idx, speed, throttle, "
        "brake, steer, clutch, gear, engine_rpm, drs, suggested_gear) VALUES "
        "(%(session_uid)s, %(session_time)s, %(frame_id)s, %(vehicle_idx)s, %(speed)s, %(throttle)s, "
        "%(brake)s, %(steer)s, %(clutch)s, %(gear)s, %(engine_rpm)s, %(drs)s, %(suggested_gear)s)"
    ),
    "tyre_data": (
        "INSERT INTO tyre_data (session_uid, session_time, frame_id, vehicle_idx, tyre_wear_fl, tyre_wear_fr, "
        "tyre_wear_rl, tyre_wear_rr, tyre_temp_surface_fl, tyre_temp_surface_fr, tyre_temp_surface_rl, "
        "tyre_temp_surface_rr, tyre_temp_inner_fl, tyre_temp_inner_fr, tyre_temp_inner_rl, tyre_temp_inner_rr, "
        "tyre_pressure_fl, tyre_pressure_fr, tyre_pressure_rl, tyre_pressure_rr, tyre_age_laps, "
        "tyre_compound_actual, tyre_compound_visual) VALUES "
        "(%(session_uid)s, %(session_time)s, %(frame_id)s, %(vehicle_idx)s, %(tyre_wear_fl)s, %(tyre_wear_fr)s, "
        "%(tyre_wear_rl)s, %(tyre_wear_rr)s, %(tyre_temp_surface_fl)s, %(tyre_temp_surface_fr)s, "
        "%(tyre_temp_surface_rl)s, %(tyre_temp_surface_rr)s, %(tyre_temp_inner_fl)s, %(tyre_temp_inner_fr)s, "
        "%(tyre_temp_inner_rl)s, %(tyre_temp_inner_rr)s, %(tyre_pressure_fl)s, %(tyre_pressure_fr)s, "
        "%(tyre_pressure_rl)s, %(tyre_pressure_rr)s, %(tyre_age_laps)s, %(tyre_compound_actual)s, "
        "%(tyre_compound_visual)s)"
    ),
    "strategy_data": (
        "INSERT INTO strategy_data (session_uid, session_time, frame_id, vehicle_idx, fuel_in_tank, fuel_capacity, "
        "fuel_remaining_laps, fuel_mix, ers_energy, ers_deploy_mode, ers_harvested_mguk, ers_harvested_mguh, "
        "ers_deployed_this_lap) VALUES (%(session_uid)s, %(session_time)s, %(frame_id)s, %(vehicle_idx)s, "
        "%(fuel_in_tank)s, %(fuel_capacity)s, %(fuel_remaining_laps)s, %(fuel_mix)s, %(ers_energy)s, "
        "%(ers_deploy_mode)s, %(ers_harvested_mguk)s, %(ers_harvested_mguh)s, %(ers_deployed_this_lap)s)"
    ),
    "race_state": (
        "INSERT INTO race_state (session_uid, session_time, frame_id, vehicle_idx, lap_number, lap_distance, "
        "total_distance, current_lap_time, last_lap_time, sector, position, delta_to_car_in_front, "
        "delta_to_leader, pit_status, num_pit_stops, penalties, warnings, result_status, driver_status) VALUES "
        "(%(session_uid)s, %(session_time)s, %(frame_id)s, %(vehicle_idx)s, %(lap_number)s, %(lap_distance)s, "
        "%(total_distance)s, %(current_lap_time)s, %(last_lap_time)s, %(sector)s, %(position)s, "
        "%(delta_to_car_in_front)s, %(delta_to_leader)s, %(pit_status)s, %(num_pit_stops)s, %(penalties)s, "
        "%(warnings)s, %(result_status)s, %(driver_status)s)"
    ),
    "car_motion": (
        "INSERT INTO car_motion (session_uid, session_time, frame_id, vehicle_idx, pos_x, pos_y, pos_z, vel_x, vel_y, "
        "vel_z, g_force_lat, g_force_long, g_force_vert, yaw, pitch, roll) VALUES (%(session_uid)s, %(session_time)s, "
        "%(frame_id)s, %(vehicle_idx)s, %(pos_x)s, %(pos_y)s, %(pos_z)s, %(vel_x)s, %(vel_y)s, %(vel_z)s, "
        "%(g_force_lat)s, %(g_force_long)s, %(g_force_vert)s, %(yaw)s, %(pitch)s, %(roll)s)"
    ),
    "session_data": (
        "INSERT INTO session_data (session_uid, session_time, frame_id, track_id, track_length, total_laps, weather, "
        "track_temperature, air_temperature, session_type, session_time_left, session_duration, safety_car_status) "
        "VALUES (%(session_uid)s, %(session_time)s, %(frame_id)s, %(track_id)s, %(track_length)s, %(total_laps)s, "
        "%(weather)s, %(track_temperature)s, %(air_temperature)s, %(session_type)s, %(session_time_left)s, "
        "%(session_duration)s, %(safety_car_status)s)"
    ),
    "events": (
        "INSERT INTO events (session_uid, session_time, frame_id, vehicle_idx, other_vehicle_idx, lap_number, "
        "event_type, event_details) VALUES (%(session_uid)s, %(session_time)s, %(frame_id)s, %(vehicle_idx)s, "
        "%(other_vehicle_idx)s, %(lap_number)s, %(event_type)s, %(event_details)s)"
    ),
    "car_damage": (
        "INSERT INTO car_damage (session_uid, session_time, frame_id, vehicle_idx, tyre_damage_fl, tyre_damage_fr, "
        "tyre_damage_rl, tyre_damage_rr, front_wing_damage, rear_wing_damage, floor_damage, diffuser_damage, "
        "sidepod_damage, engine_damage, gearbox_damage) VALUES (%(session_uid)s, %(session_time)s, %(frame_id)s, "
        "%(vehicle_idx)s, %(tyre_damage_fl)s, %(tyre_damage_fr)s, %(tyre_damage_rl)s, %(tyre_damage_rr)s, "
        "%(front_wing_damage)s, %(rear_wing_damage)s, %(floor_damage)s, %(diffuser_damage)s, %(sidepod_damage)s, "
        "%(engine_damage)s, %(gearbox_damage)s)"
    ),
}

_TYRE_DATA_NULLS: Dict[str, None] = {
    "tyre_wear_fl": None,
    "tyre_wear_fr": None,
    "tyre_wear_rl": None,
    "tyre_wear_rr": None,
    "tyre_temp_surface_fl": None,
    "tyre_temp_surface_fr": None,
    "tyre_temp_surface_rl": None,
    "tyre_temp_surface_rr": None,
    "tyre_temp_inner_fl": None,
    "tyre_temp_inner_fr": None,
    "tyre_temp_inner_rl": None,
    "tyre_temp_inner_rr": None,
    "tyre_pressure_fl": None,
    "tyre_pressure_fr": None,
    "tyre_pressure_rl": None,
    "tyre_pressure_rr": None,
    "tyre_age_laps": None,
    "tyre_compound_actual": None,
    "tyre_compound_visual": None,
}

_REPLACE_PARTICIPANTS_SQL = (
    "REPLACE INTO participants (session_uid, vehicle_idx, driver_id, name, team_id, race_number, nationality, "
    "ai_controlled) VALUES (%(session_uid)s, %(vehicle_idx)s, %(driver_id)s, %(name)s, %(team_id)s, "
    "%(race_number)s, %(nationality)s, %(ai_controlled)s)"
)


def _env_bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _mysql_config_from_env() -> Dict[str, Any]:
    return {
        "host": os.getenv("F1_MYSQL_HOST", "127.0.0.1"),
        "port": int(os.getenv("F1_MYSQL_PORT", "3306")),
        "user": os.getenv("F1_MYSQL_USER", "root"),
        "password": os.getenv("F1_MYSQL_PASSWORD", ""),
        "database": os.getenv("F1_MYSQL_DATABASE", "f1_telemetry"),
        "charset": "utf8mb4",
        "autocommit": False,
    }


def _truncate_participant_row(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    name = out.get("name")
    if isinstance(name, str) and len(name) > 64:
        out["name"] = name[:64]
    return out


def parsed_to_db_rows(parsed: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """Map a single parse_f1_packet() result to (table_name, row) pairs."""
    out: List[Tuple[str, Dict[str, Any]]] = []
    if "driver_inputs" in parsed:
        r = row_for_mysql_table("driver_inputs", parsed)
        if r:
            out.append(("driver_inputs", r))
    if "tyre_data" in parsed:
        r = row_for_mysql_table("tyre_data", parsed)
        if r:
            out.append(("tyre_data", r))
    elif "tyre_wear_partial" in parsed:
        tw = parsed["tyre_wear_partial"]
        if isinstance(tw, dict):
            base = {
                "session_uid": parsed.get("session_uid"),
                "session_time": parsed.get("session_time"),
                "frame_id": parsed.get("frame_identifier"),
                "vehicle_idx": int(parsed.get("player_car_index", 0)),
            }
            row = {**base, **_TYRE_DATA_NULLS, **tw}
            out.append(("tyre_data", row))
    elif "tyre_status" in parsed:
        ts = parsed["tyre_status"]
        if isinstance(ts, dict):
            base = {
                "session_uid": parsed.get("session_uid"),
                "session_time": parsed.get("session_time"),
                "frame_id": parsed.get("frame_identifier"),
                "vehicle_idx": int(parsed.get("player_car_index", 0)),
            }
            row = {**base, **_TYRE_DATA_NULLS, **ts}
            out.append(("tyre_data", row))
    if "strategy_data" in parsed:
        r = row_for_mysql_table("strategy_data", parsed)
        if r:
            out.append(("strategy_data", r))
    if "race_state" in parsed:
        r = row_for_mysql_table("race_state", parsed)
        if r:
            out.append(("race_state", r))
    if "car_motion" in parsed:
        r = row_for_mysql_table("car_motion", parsed)
        if r:
            out.append(("car_motion", r))
    if "session_data" in parsed:
        r = row_for_mysql_table("session_data", parsed)
        if r:
            out.append(("session_data", r))
    if "events" in parsed:
        r = row_for_mysql_table("events", parsed)
        if r:
            out.append(("events", r))
    if "car_damage" in parsed:
        r = row_for_mysql_table("car_damage", parsed)
        if r:
            out.append(("car_damage", r))
    if "participants" in parsed:
        for pr in participant_rows_for_mysql(parsed):
            out.append(("participants", _truncate_participant_row(pr)))
    return out


class TelemetryMysqlSink:
    """
    Async-style writer: UDP thread enqueues parsed dicts; a worker batches INSERTs.

    Environment:
      F1_MYSQL_ENABLED=1          — turn on (default off)
      F1_MYSQL_HOST, F1_MYSQL_PORT, F1_MYSQL_USER, F1_MYSQL_PASSWORD, F1_MYSQL_DATABASE
      F1_MYSQL_WRITE_EVERY_N=1    — keep only 1/N of high-rate rows (by frame_id modulo N)
      F1_MYSQL_QUEUE_MAX=8000     — drop oldest if full
      F1_MYSQL_BATCH_MS=50        — flush interval
      F1_MYSQL_BATCH_ROWS=250     — max rows per table per flush
    """

    def __init__(
        self,
        *,
        enabled: bool,
        connect_kwargs: Dict[str, Any],
        write_every_n: int = 1,
        queue_max: int = 8000,
        batch_ms: float = 50.0,
        batch_rows: int = 250,
    ) -> None:
        self._enabled = enabled
        self._connect_kwargs = connect_kwargs
        self._write_every_n = max(1, write_every_n)
        self._batch_ms = max(5.0, batch_ms)
        self._batch_rows = max(10, batch_rows)
        self._queue: queue.Queue[Optional[Dict[str, Any]]] = queue.Queue(maxsize=max(100, queue_max))
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._dropped = 0
        self._pymysql: Any = None

    @classmethod
    def from_env(cls) -> Optional[TelemetryMysqlSink]:
        if not _env_bool("F1_MYSQL_ENABLED", False):
            return None
        try:
            import pymysql  # noqa: F401
        except ImportError:
            logger.error("F1_MYSQL_ENABLED=1 but pymysql is not installed. Run: pip install pymysql")
            return None
        cfg = _mysql_config_from_env()
        if not cfg.get("password"):
            logger.warning("F1_MYSQL_ENABLED=1 but F1_MYSQL_PASSWORD is empty; connection may fail.")
        every_n = max(1, int(os.getenv("F1_MYSQL_WRITE_EVERY_N", "1")))
        qmax = int(os.getenv("F1_MYSQL_QUEUE_MAX", "8000"))
        batch_ms = float(os.getenv("F1_MYSQL_BATCH_MS", "50"))
        batch_rows = int(os.getenv("F1_MYSQL_BATCH_ROWS", "250"))
        return cls(
            enabled=True,
            connect_kwargs=cfg,
            write_every_n=every_n,
            queue_max=qmax,
            batch_ms=batch_ms,
            batch_rows=batch_rows,
        )

    def start(self) -> None:
        if not self._enabled:
            return
        import pymysql

        self._pymysql = pymysql
        self._stop.clear()
        self._worker = threading.Thread(target=self._run_worker, daemon=True, name="telemetry-mysql-sink")
        self._worker.start()
        logger.info(
            "MySQL telemetry sink started (db=%s, every_n=%s)",
            self._connect_kwargs.get("database"),
            self._write_every_n,
        )

    def stop(self) -> None:
        if not self._enabled or not self._worker:
            return
        self._queue.put(None)
        self._stop.set()
        self._worker.join(timeout=5.0)
        self._worker = None
        logger.info("MySQL telemetry sink stopped (dropped_queue=%s)", self._dropped)

    def offer(self, parsed: Dict[str, Any]) -> None:
        if not self._enabled:
            return
        try:
            self._queue.put_nowait(parsed)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            self._dropped += 1
            try:
                self._queue.put_nowait(parsed)
            except queue.Full:
                self._dropped += 1

    def _should_skip_high_rate(self, table: str, frame_id: Optional[int]) -> bool:
        if table not in _HIGH_RATE_TABLES:
            return False
        if self._write_every_n <= 1:
            return False
        if frame_id is None:
            return False
        return (int(frame_id) % self._write_every_n) != 0

    def _connect(self):
        return self._pymysql.connect(**self._connect_kwargs)

    def _flush(self, conn: Any, batches: Dict[str, List[Dict[str, Any]]]) -> bool:
        cur = conn.cursor()
        ok = True
        try:
            for table, rows in batches.items():
                if not rows:
                    continue
                if table == "participants":
                    cur.executemany(_REPLACE_PARTICIPANTS_SQL, rows)
                    continue
                sql = _INSERT_SQL.get(table)
                if not sql:
                    continue
                cur.executemany(sql, rows)
            conn.commit()
        except Exception:
            conn.rollback()
            ok = False
            logger.exception("MySQL flush failed (%s tables)", len(batches))
        finally:
            cur.close()
        return ok

    def _run_worker(self) -> None:
        import time as time_mod

        batches: Dict[str, List[Dict[str, Any]]] = {t: [] for t in list(_INSERT_SQL.keys()) + ["participants"]}

        def try_connect() -> Any:
            try:
                c = self._connect()
                logger.info("MySQL connected to %s", self._connect_kwargs.get("database"))
                return c
            except Exception:
                logger.exception("MySQL connect failed")
                return None

        conn: Any = try_connect()
        next_flush = time_mod.monotonic() + self._batch_ms / 1000.0

        while True:
            wait = next_flush - time_mod.monotonic()
            timeout = 0.25
            if wait > 0:
                timeout = min(0.25, max(0.02, wait))

            try:
                item = self._queue.get(timeout=timeout)
            except queue.Empty:
                item = _SKIP
            else:
                if item is None:
                    break

            if isinstance(item, dict):
                from telemetry.formation_hold import REGISTRY as _formation

                item = _formation.apply_parsed(item)
                fid = item.get("frame_identifier")
                rows = parsed_to_db_rows(item)
                rows = _formation.filter_pg_rows(item, rows)
                for table, row in rows:
                    if self._should_skip_high_rate(table, fid if isinstance(fid, int) else None):
                        continue
                    batches[table].append(row)
                    if len(batches[table]) >= self._batch_rows:
                        if conn and not self._flush(conn, {table: list(batches[table])}):
                            try:
                                conn.close()
                            except Exception:
                                pass
                            conn = None
                        batches[table].clear()

            now = time_mod.monotonic()
            if now >= next_flush:
                pending = {k: list(v) for k, v in batches.items() if v}
                if pending:
                    if conn:
                        if not self._flush(conn, pending):
                            try:
                                conn.close()
                            except Exception:
                                pass
                            conn = None
                    for k in pending:
                        batches[k].clear()
                if conn is None:
                    conn = try_connect()
                next_flush = now + self._batch_ms / 1000.0

        if conn:
            pending = {k: list(v) for k, v in batches.items() if v}
            if pending:
                self._flush(conn, pending)
            try:
                conn.close()
            except Exception:
                pass


def create_mysql_sink_from_env() -> Optional[TelemetryMysqlSink]:
    sink = TelemetryMysqlSink.from_env()
    if sink:
        sink.start()
    return sink
