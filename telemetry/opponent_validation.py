"""Validation of the two-dataset recording (player car + opponent_* tables).

  python -m telemetry.opponent_validation scratch   synthetic F1 26 races through the real UDP
                                                    listener and sink into a throwaway database
                                                    (all schema files applied), checked, then dropped
  python -m telemetry.opponent_validation migrate   apply database/11_opponent_telemetry.sql (additive)
  python -m telemetry.opponent_validation audit [--session UID]
                                                    read-only checks on the real database after a race

Packets are built byte for byte from the F1 26 UDP specification (sizes asserted).
"""
from __future__ import annotations

import argparse
import math
import socket
import struct
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from telemetry.parser import (
    FINAL_CLASSIFICATION_CAR_SIZE,
    FINAL_CLASSIFICATION_PACKET_SIZE,
    HEADER_FORMAT,
    LAP_HISTORY_SIZE,
    LAYOUT_2026,
    PACKET_HEADER_SIZE,
    PARTICIPANT_NAME_LEN,
    SESSION_HISTORY_LAPS,
    SESSION_HISTORY_PACKET_SIZE,
    SESSION_HISTORY_STINTS,
)

DATABASE_DIR = Path(__file__).resolve().parents[2] / "database"
MIGRATION = DATABASE_DIR / "11_opponent_telemetry.sql"
PLAYER_TABLES = (
    "driver_input", "tyre_state", "strategy_state", "race_state", "car_motion", "car_damage",
    "session_condition", "session_event", "session_participant", "car_setup", "tyre_set", "lap",
)
OPPONENT_TABLES = ("opponent_participant", "opponent_lap", "opponent_stint", "opponent_result")


# --- F1 26 packet builders ------------------------------------------------------------------

def header(packet_id: int, uid: int, session_time: float, frame: int, player: int, overall: Optional[int] = None) -> bytes:
    return struct.pack(
        HEADER_FORMAT, 2026, 26, 1, 0, 1, packet_id, uid, session_time, frame,
        frame if overall is None else overall, player, 255,
    )


@dataclass
class CarFrame:
    lap: int
    last_lap_ms: int
    position: int
    pit_status: int = 0
    pit_stops: int = 0
    result_status: int = 2
    lap_distance: float = 100.0


def lap_data_packet(uid: int, t: float, frame: int, player: int, cars: Dict[int, CarFrame], overall: int) -> bytes:
    size = LAYOUT_2026.lap_data_size
    body = bytearray(size * LAYOUT_2026.max_cars + 2)
    for idx, c in cars.items():
        off = idx * size
        struct.pack_into("<II", body, off, c.last_lap_ms, 30000)
        struct.pack_into("<ff", body, off + 20, c.lap_distance, c.lap_distance + 5000.0 * max(0, c.lap - 1))
        body[off + 32] = c.position
        body[off + 33] = c.lap
        body[off + 34] = c.pit_status
        body[off + 35] = c.pit_stops
        body[off + 44] = 4
        body[off + 45] = c.result_status
    packet = header(2, uid, t, frame, player, overall) + bytes(body)
    assert len(packet) == 1399
    return packet


def car_status_packet(uid: int, t: float, frame: int, player: int, tyres: Dict[int, Tuple[int, int, int]], overall: int) -> bytes:
    size = LAYOUT_2026.car_status_size
    body = bytearray(size * LAYOUT_2026.max_cars)
    off_c = LAYOUT_2026.status_compound_offset
    for idx, (actual, visual, age) in tyres.items():
        off = idx * size
        struct.pack_into("<f", body, off + 5, 50.0)
        struct.pack_into("<f", body, off + 9, 110.0)
        body[off + off_c], body[off + off_c + 1], body[off + off_c + 2] = actual, visual, age
    packet = header(7, uid, t, frame, player, overall) + bytes(body)
    assert len(packet) == 1445
    return packet


def session_history_packet(
    uid: int, t: float, frame: int, player: int, car_idx: int,
    laps: Sequence[Tuple[int, int, int, int, int]], stints: Sequence[Tuple[int, int, int]], overall: int,
) -> bytes:
    """``laps``: (lap_ms, s1_ms, s2_ms, s3_ms, valid_flags), the last one may be the partial current lap."""
    body = bytearray(SESSION_HISTORY_PACKET_SIZE - PACKET_HEADER_SIZE)
    body[0:7] = bytes([car_idx, len(laps), len(stints), 1, 1, 1, 1])
    for i, (lap_ms, s1, s2, s3, flags) in enumerate(laps[:SESSION_HISTORY_LAPS]):
        struct.pack_into(
            "<IHBHBHBB", body, 7 + i * LAP_HISTORY_SIZE,
            lap_ms, s1 % 60000, s1 // 60000, s2 % 60000, s2 // 60000, s3 % 60000, s3 // 60000, flags,
        )
    base = 7 + SESSION_HISTORY_LAPS * LAP_HISTORY_SIZE
    for i, s in enumerate(stints[:SESSION_HISTORY_STINTS]):
        body[base + 3 * i: base + 3 * i + 3] = bytes(s)
    return header(11, uid, t, frame, player, overall) + bytes(body)


def final_classification_packet(uid: int, t: float, frame: int, player: int, cars: Dict[int, Dict[str, Any]], overall: int) -> bytes:
    body = bytearray(FINAL_CLASSIFICATION_PACKET_SIZE - PACKET_HEADER_SIZE)
    body[0] = len(cars)
    for idx, c in cars.items():
        off = 1 + idx * FINAL_CLASSIFICATION_CAR_SIZE
        struct.pack_into(
            "<7BIdBBB", body, off, c["position"], c["num_laps"], c["grid"], c.get("points", 0), c["pit_stops"],
            c["result_status"], c.get("result_reason", 2), c["best_lap_ms"], c["total_time_s"], 0, 0, len(c["stints"]),
        )
        for i, (end_lap, actual, visual) in enumerate(c["stints"]):
            body[off + 22 + i] = actual
            body[off + 30 + i] = visual
            body[off + 38 + i] = end_lap
    return header(8, uid, t, frame, player, overall) + bytes(body)


def participants_packet(uid: int, t: float, frame: int, player: int, cars: Dict[int, Tuple[int, str, int]], overall: int) -> bytes:
    """``cars``: idx -> (ai_controlled, name, your_telemetry); active cars are 0..len(cars)-1."""
    size = LAYOUT_2026.participant_size
    body = bytearray(1 + size * LAYOUT_2026.max_cars)
    body[0] = len(cars)
    for idx, (ai, name, telemetry) in cars.items():
        off = 1 + idx * size
        body[off] = ai
        struct.pack_into("<H", body, off + 1, 10 + idx)
        struct.pack_into("<H", body, off + 5, 1 + idx)
        body[off + 8] = 40 + idx
        raw = name.encode()[: PARTICIPANT_NAME_LEN - 1]
        body[off + 10: off + 10 + len(raw)] = raw
        body[off + 10 + PARTICIPANT_NAME_LEN] = telemetry
    packet = header(4, uid, t, frame, player, overall) + bytes(body)
    assert len(packet) == 1470
    return packet


def flashback_packet(uid: int, t: float, frame: int, player: int, target_t: float, overall: int) -> bytes:
    return header(3, uid, t, frame, player, overall) + b"FLBK" + struct.pack("<If", frame, target_t) + bytes(4)


# --- synthetic race ---------------------------------------------------------------------------

PLAYER_IDX = 2
OPPONENTS = (0, 1, 3)


def lap_ms(idx: int, lap: int) -> int:
    return 90_000 + 400 * idx + 150 * lap


def sectors(ms: int) -> Tuple[int, int, int]:
    s1 = ms * 3 // 10
    s2 = ms * 4 // 10
    return s1, s2, ms - s1 - s2


@dataclass
class RacePlan:
    total_laps: int = 6
    pit_car: int = 1
    pit_lap: int = 3
    retire_car: int = 3
    retire_after_lap: int = 4
    stop_at_time: Optional[float] = None          # recording ends mid-race
    flashback: Optional[Tuple[float, float]] = None  # (at time, rewind to time)
    step_s: float = 1.0
    expected: Dict[str, Any] = field(default_factory=dict)


def _car_state(idx: int, t: float, plan: RacePlan) -> Tuple[int, int, int, bool, bool]:
    """(current lap, last lap ms, completed laps, in pit lane, retired) at session time t."""
    done, elapsed = 0, 0.0
    retired = idx == plan.retire_car
    limit = plan.retire_after_lap if retired else plan.total_laps
    while done < limit and elapsed + lap_ms(idx, done + 1) / 1000.0 <= t:
        elapsed += lap_ms(idx, done + 1) / 1000.0
        done += 1
    finished = done >= limit
    current = min(done + 1, plan.total_laps) if not (retired and finished) else done
    last = lap_ms(idx, done) if done else 0
    in_lap_t = t - elapsed
    pitting = (
        idx == plan.pit_car and current == plan.pit_lap and not finished
        and in_lap_t > lap_ms(idx, current) / 1000.0 - 25.0
    )
    return current, last, done, pitting, retired and finished


def _tyre(idx: int, plan: RacePlan, done: int, pitting: bool, t: float) -> Tuple[int, int, int]:
    if idx == plan.pit_car:
        cur_lap_t = t - sum(lap_ms(idx, n) / 1000.0 for n in range(1, done + 1))
        changed = done >= plan.pit_lap or (pitting and cur_lap_t > lap_ms(idx, done + 1) / 1000.0 - 12.0)
        if changed:
            return 17, 17, max(0, done - plan.pit_lap)
    return 18, 18, 2 + done


def race_packets(uid: int, plan: RacePlan) -> Iterator[bytes]:
    cars = (PLAYER_IDX,) + OPPONENTS
    end_t = max(sum(lap_ms(i, n) / 1000.0 for n in range(1, plan.total_laps + 1)) for i in cars) + 3.0
    names = {0: (1, "AI Zero", 1), 1: (1, "AI One", 1), 2: (0, "Player", 1), 3: (1, "AI Three", 1)}
    t, frame, overall, hist_i = 0.0, 0, 0, 0
    flashed = False
    while t <= end_t:
        if plan.stop_at_time is not None and t >= plan.stop_at_time:
            return
        if plan.flashback and not flashed and t >= plan.flashback[0]:
            flashed = True
            overall += 1
            yield flashback_packet(uid, t, frame, PLAYER_IDX, plan.flashback[1], overall)
            t = plan.flashback[1]
            frame = int(t / plan.step_s)
        frames: Dict[int, CarFrame] = {}
        tyres: Dict[int, Tuple[int, int, int]] = {}
        order = []
        for idx in cars:
            cur, last, done, pitting, retired = _car_state(idx, t, plan)
            finished = done >= plan.total_laps
            status = 7 if retired else (3 if finished else 2)
            stops = 1 if idx == plan.pit_car and done >= plan.pit_lap else 0
            frames[idx] = CarFrame(cur, last, 0, 1 if pitting else 0, stops, status, 100.0 + 10 * (t % 90))
            tyres[idx] = _tyre(idx, plan, done, pitting, t)
            order.append((-done, idx))
        for pos, (_, idx) in enumerate(sorted(order), start=1):
            frames[idx].position = pos
        overall += 1
        yield lap_data_packet(uid, t, frame, PLAYER_IDX, frames, overall)
        yield car_status_packet(uid, t, frame, PLAYER_IDX, tyres, overall)
        idx = cars[hist_i % len(cars)]
        hist_i += 1
        yield _history_for(uid, t, frame, idx, plan, overall)
        if frame % 5 == 0:
            yield participants_packet(uid, t, frame, PLAYER_IDX, names, overall)
        t += plan.step_s
        frame += 1
    overall += 1
    classified = {}
    for pos, idx in enumerate(sorted(cars, key=lambda i: (i == plan.retire_car, sum(lap_ms(i, n) for n in range(1, plan.total_laps + 1)))), start=1):
        n = plan.retire_after_lap if idx == plan.retire_car else plan.total_laps
        classified[idx] = {
            "position": pos, "num_laps": n, "grid": idx + 1, "pit_stops": 1 if idx == plan.pit_car else 0,
            "result_status": 7 if idx == plan.retire_car else 3, "best_lap_ms": lap_ms(idx, 1),
            "total_time_s": sum(lap_ms(idx, k) for k in range(1, n + 1)) / 1000.0,
            "stints": _stints(idx, plan, n, final=True),
        }
    yield final_classification_packet(uid, t, frame, PLAYER_IDX, classified, overall)
    for idx in cars:
        yield _history_for(uid, t, frame, idx, plan, overall)


def _stints(idx: int, plan: RacePlan, done: int, final: bool = False) -> List[Tuple[int, int, int]]:
    last = done if final else 255
    if idx == plan.pit_car and done >= plan.pit_lap:
        return [(plan.pit_lap, 18, 18), (last, 17, 17)]
    return [(last, 18, 18)]


def _history_for(uid: int, t: float, frame: int, idx: int, plan: RacePlan, overall: int) -> bytes:
    _, _, done, _, _ = _car_state(idx, t, plan)
    laps = [(lap_ms(idx, n), *sectors(lap_ms(idx, n)), 0x0F) for n in range(1, done + 1)]
    limit = plan.retire_after_lap if idx == plan.retire_car else plan.total_laps
    if done < limit:
        laps.append((0, 28_000, 0, 0, 0x0F))
    return session_history_packet(uid, t, frame, PLAYER_IDX, idx, laps, _stints(idx, plan, done), overall)


# --- scratch database run -------------------------------------------------------------------

def _pg_kwargs(dbname: Optional[str] = None) -> Dict[str, Any]:
    from telemetry.lap_builder import load_pg_kwargs

    kw = dict(load_pg_kwargs())
    if dbname:
        kw["dbname"] = dbname
    return kw


def _schema_files() -> List[Path]:
    return sorted(p for p in DATABASE_DIR.glob("[0-9][0-9]_*.sql"))


def _apply(conn: Any, path: Path) -> None:
    with conn.cursor() as cur:
        cur.execute(path.read_text(encoding="utf-8"))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def record(packets: Sequence[bytes], dbname: str, record_opponents: bool = True) -> Dict[str, Any]:
    """Send packets over UDP to the real listener + sink, then stop both (final flush)."""
    from telemetry.pg_sink import TelemetryPgSink
    from telemetry.state import TelemetryState
    from telemetry.udp_listener import UdpTelemetryListener

    sink = TelemetryPgSink(enabled=True, connect_kwargs=_pg_kwargs(dbname), record_opponents=record_opponents)
    sink.start()
    port = _free_port()
    state = TelemetryState()
    listener = UdpTelemetryListener(state, host="127.0.0.1", port=port, pg_sink=sink)
    listener.start()
    deadline = time.time() + 10
    while not listener.get_status()["listening"] and time.time() < deadline:
        time.sleep(0.05)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tx:
        for i, p in enumerate(packets):
            tx.sendto(p, ("127.0.0.1", port))
            if i % 20 == 0:
                time.sleep(0.002)
    deadline = time.time() + 20
    while listener.get_status()["packet_count"] < len(packets) and time.time() < deadline:
        time.sleep(0.05)
    received = listener.get_status()["packet_count"]
    while sink.get_status()["queue_size"] and time.time() < deadline:
        time.sleep(0.05)
    time.sleep(0.3)
    listener.stop()
    sink.stop()
    status = sink.get_status()
    status["sent"], status["received"] = len(packets), received
    status["live_state_keys"] = sorted(state.get_latest())
    return status


def _rows(cur: Any, sql: str, args: Tuple = ()) -> List[Tuple]:
    cur.execute(sql, args)
    return cur.fetchall()


def _player_snapshot(cur: Any, uid: int) -> Dict[str, List[Tuple]]:
    out = {}
    for table in PLAYER_TABLES:
        cols = [r[0] for r in _rows(
            cur, "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = %s AND column_name NOT IN ('id', 'lap_id', 'created_at', 'session_uid', "
            "'first_seen_at', 'last_updated_at', 'updated_at') ORDER BY ordinal_position", (table,))]
        out[table] = sorted(
            _rows(cur, f"SELECT {', '.join(cols)} FROM {table} WHERE session_uid = %s", (uid,)), key=repr
        )
    return out


class Checks:
    def __init__(self) -> None:
        self.results: List[Tuple[bool, str]] = []

    def check(self, ok: bool, what: str) -> None:
        self.results.append((bool(ok), what))
        print(f"  [{'PASS' if ok else 'FAIL'}] {what}")

    @property
    def ok(self) -> bool:
        return all(ok for ok, _ in self.results)


def _check_race(c: Checks, cur: Any, uid: int, plan: RacePlan, complete: bool) -> None:
    from telemetry.pg_sink import to_pg_session_uid

    uid = to_pg_session_uid(uid)
    for table in OPPONENT_TABLES:
        n = _rows(cur, f"SELECT count(*) FROM {table} WHERE session_uid = %s AND vehicle_idx = %s", (uid, PLAYER_IDX))[0][0]
        c.check(n == 0, f"{table}: no player-car rows")
    for table in ("race_state", "tyre_state", "strategy_state", "session_participant"):
        idxs = [r[0] for r in _rows(cur, f"SELECT DISTINCT vehicle_idx FROM {table} WHERE session_uid = %s", (uid,))]
        c.check(idxs == [PLAYER_IDX], f"{table}: player car only (vehicle_idx {idxs})")
    laps = {
        (r[0], r[1]): r[2:]
        for r in _rows(
            cur,
            "SELECT vehicle_idx, lap_number, lap_time_ms, last_lap_time_ms, sector1_ms, pitted, "
            "compound_actual_start, compound_actual_end, tyre_age_start, position_end "
            "FROM opponent_lap WHERE session_uid = %s",
            (uid,),
        )
    }
    for idx in OPPONENTS:
        limit = plan.retire_after_lap if idx == plan.retire_car else plan.total_laps
        if not complete and plan.stop_at_time is not None:
            last_t = (math.ceil(plan.stop_at_time / plan.step_s) - 1) * plan.step_s
            limit = min(limit, _car_state(idx, last_t, plan)[2])
        got = sorted(n for (i, n) in laps if i == idx)
        c.check(got == list(range(1, limit + 1)), f"car {idx}: laps {got} recorded (expected 1..{limit})")
        # Every lap has at least one source; the sources agree. A race cut short may miss the history of its last lap.
        times_ok = all(
            {laps[(idx, n)][0], laps[(idx, n)][1]} - {None} == {lap_ms(idx, n)} for n in got
        )
        c.check(times_ok, f"car {idx}: lap times match (history and lap data)")
        with_history = [n for n in got if laps[(idx, n)][0] is not None]
        c.check(
            all(laps[(idx, n)][2] == sectors(lap_ms(idx, n))[0] for n in with_history)
            and (not complete or len(with_history) == len(got)),
            f"car {idx}: sector 1 times match ({len(with_history)}/{len(got)} laps with history)",
        )
    p = plan.pit_car
    if (p, plan.pit_lap) in laps:
        row = laps[(p, plan.pit_lap)]
        c.check(row[3] == 1, f"car {p} lap {plan.pit_lap}: pitted = 1")
        c.check((row[4], row[5]) == (18, 17), f"car {p} lap {plan.pit_lap}: compound 18 at start, 17 at end ({row[4]}, {row[5]})")
    if (p, plan.pit_lap + 1) in laps:
        row = laps[(p, plan.pit_lap + 1)]
        c.check((row[4], row[6]) == (17, 0), f"car {p} lap {plan.pit_lap + 1}: starts on 17 at age 0 ({row[4]}, {row[6]})")
    others = [v for (i, n), v in laps.items() if i != p and n > 1 and v[3] is not None]
    c.check(all(v[3] == 0 for v in others), "no other car flagged as pitted")
    stints = _rows(
        cur, "SELECT source, stint_idx, end_lap, compound_actual FROM opponent_stint "
        "WHERE session_uid = %s AND vehicle_idx = %s ORDER BY source, stint_idx", (uid, p),
    )
    hist = [s[1:] for s in stints if s[0] == "history"]
    if complete or (plan.stop_at_time and _car_state(p, plan.stop_at_time, plan)[2] >= plan.pit_lap):
        c.check(hist[:1] == [(0, plan.pit_lap, 18)] and len(hist) == 2, f"car {p}: stint history {hist}")
    results = _rows(cur, "SELECT vehicle_idx, num_laps, result_status FROM opponent_result WHERE session_uid = %s ORDER BY 1", (uid,))
    if complete:
        c.check([r[0] for r in results] == list(OPPONENTS), f"final classification for opponents only {results}")
        cls = [s[1:] for s in stints if s[0] == "classification"]
        c.check(cls == [(0, plan.pit_lap, 18), (1, plan.total_laps, 17)], f"car {p}: classification stints {cls}")
    else:
        c.check(results == [], "no classification for an unfinished race")
    names = _rows(cur, "SELECT vehicle_idx, ai_controlled, display_name FROM opponent_participant WHERE session_uid = %s ORDER BY 1", (uid,))
    c.check([r[0] for r in names] == list(OPPONENTS), f"opponent roster {[(r[0], r[2]) for r in names]}")


def scratch(keep: bool = False) -> bool:
    import psycopg

    from telemetry.pg_sink import to_pg_session_uid

    name = f"telemetry_validation_{uuid.uuid4().hex[:8]}"
    admin = psycopg.connect(**_pg_kwargs(), autocommit=True)
    admin.execute(f'CREATE DATABASE "{name}"')
    print(f"scratch database {name}")
    c = Checks()
    try:
        with psycopg.connect(**_pg_kwargs(name), autocommit=True) as conn:
            for path in _schema_files():
                _apply(conn, path)
            print(f"  applied {', '.join(p.name for p in _schema_files())}")
        uids = {"full": 9_100_000_001, "player_only": 9_100_000_002, "cut": 9_100_000_003, "flashback": 9_100_000_004}
        full = RacePlan()
        print("\nrace 1: complete race, both datasets")
        st = record(list(race_packets(uids["full"], full)), name)
        c.check(st["received"] == st["sent"], f"UDP packets received {st['received']}/{st['sent']}")
        c.check(st["opponents"]["rows_dropped"] == 0 and st["dropped"] == 0, f"nothing dropped {st['opponents']}")
        c.check("session_history" not in st["live_state_keys"] and "final_classification" not in st["live_state_keys"],
                "session history / classification kept out of the live dashboard state")
        print("race 2: same race with opponent recording off")
        record(list(race_packets(uids["player_only"], full)), name, record_opponents=False)
        print("race 3: recording stops mid-race (lap 3)")
        cut = RacePlan(stop_at_time=2.5 * 90.5)
        record(list(race_packets(uids["cut"], cut)), name)
        print("race 4: flashback in lap 4 back into lap 3")
        fb = RacePlan(flashback=(3.4 * 90.5, 2.6 * 90.5))
        record(list(race_packets(uids["flashback"], fb)), name)

        with psycopg.connect(**_pg_kwargs(name), autocommit=True) as conn, conn.cursor() as cur:
            print("\nchecks: complete race")
            _check_race(c, cur, uids["full"], full, complete=True)
            print("checks: player dataset identical with and without opponent recording")
            a = _player_snapshot(cur, to_pg_session_uid(uids["full"]))
            b = _player_snapshot(cur, to_pg_session_uid(uids["player_only"]))
            for table in PLAYER_TABLES:
                c.check(a[table] == b[table], f"{table}: {len(a[table])} rows, identical")
            n = _rows(cur, "SELECT count(*) FROM opponent_lap WHERE session_uid = %s", (to_pg_session_uid(uids["player_only"]),))[0][0]
            c.check(n == 0, "opponent recording off: no opponent rows")
            print("checks: race cut short")
            _check_race(c, cur, uids["cut"], cut, complete=False)
            print("checks: flashback")
            _check_race(c, cur, uids["flashback"], fb, complete=True)
            same = (
                _rows(cur, "SELECT vehicle_idx, lap_number, lap_time_ms, last_lap_time_ms, pitted, compound_actual_start, "
                      "compound_actual_end FROM opponent_lap WHERE session_uid = %s ORDER BY 1, 2", (to_pg_session_uid(uids["flashback"]),))
                == _rows(cur, "SELECT vehicle_idx, lap_number, lap_time_ms, last_lap_time_ms, pitted, compound_actual_start, "
                         "compound_actual_end FROM opponent_lap WHERE session_uid = %s ORDER BY 1, 2", (to_pg_session_uid(uids["full"]),))
            )
            c.check(same, "flashback race ends with the same opponent laps as the uninterrupted race")
            print("checks: database guard and combined view")
            uid = to_pg_session_uid(uids["full"])
            cur.execute(
                "INSERT INTO opponent_lap (session_uid, vehicle_idx, lap_number, lap_time_ms) VALUES (%s, %s, 99, 1)",
                (uid, PLAYER_IDX),
            )
            n = _rows(cur, "SELECT count(*) FROM opponent_lap WHERE session_uid = %s AND vehicle_idx = %s", (uid, PLAYER_IDX))[0][0]
            c.check(n == 0, "trigger drops a player-car row written directly to opponent_lap")
            cur.execute(
                "INSERT INTO lap (session_uid, vehicle_idx, lap_number, lap_time_ms) VALUES (%s, %s, 1, 91000)", (uid, PLAYER_IDX)
            )
            view = _rows(cur, "SELECT dataset, count(*), count(DISTINCT vehicle_idx) FROM all_car_lap WHERE session_uid = %s GROUP BY 1 ORDER BY 1", (uid,))
            c.check(view == [("opponent", 16, 3), ("player", 1, 1)], f"all_car_lap view {view}")
            size = _rows(cur, "SELECT pg_total_relation_size('opponent_lap') + pg_total_relation_size('opponent_stint')")[0][0]
            print(f"  opponent tables after 4 races: {size / 1024:.0f} kB")
    finally:
        if not keep:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            print(f"\ndropped {name}")
        admin.close()
    print(f"\n{sum(ok for ok, _ in c.results)}/{len(c.results)} checks passed")
    return c.ok


# --- real database ----------------------------------------------------------------------------

def migrate() -> None:
    import psycopg

    with psycopg.connect(**_pg_kwargs(), autocommit=True) as conn, conn.cursor() as cur:
        counts = {t: _rows(cur, f"SELECT count(*) FROM {t}")[0][0] for t in ("session", "lap", "race_state", "session_participant")}
        _apply(conn, MIGRATION)
        after = {t: _rows(cur, f"SELECT count(*) FROM {t}")[0][0] for t in counts}
        present = [r[0] for r in _rows(cur, "SELECT table_name FROM information_schema.tables WHERE table_name = ANY(%s)", (list(OPPONENT_TABLES),))]
    print(f"applied {MIGRATION.name}; opponent tables: {sorted(present)}")
    print(f"player data row counts unchanged: {counts == after} {after}")


def audit(session_uid: Optional[int] = None) -> None:
    from telemetry.lap_builder import connect

    conn = connect()
    cur = conn.cursor()
    if session_uid is None:
        r = _rows(cur, "SELECT session_uid FROM opponent_lap GROUP BY 1 ORDER BY max(updated_at) DESC LIMIT 1")
        if not r:
            print("no opponent laps recorded yet")
            return
        session_uid = r[0][0]
    player = _rows(cur, "SELECT primary_vehicle_idx, track_id, total_laps_configured FROM session WHERE session_uid = %s", (session_uid,))
    print(f"session {session_uid}: player car {player[0][0] if player else '?'}, track {player[0][1] if player else '?'}, laps {player[0][2] if player else '?'}")
    pidx = player[0][0] if player else None
    for table in OPPONENT_TABLES:
        n = _rows(cur, f"SELECT count(*), count(*) FILTER (WHERE vehicle_idx = %s) FROM {table} WHERE session_uid = %s", (pidx, session_uid))[0]
        print(f"  {table:<22} rows {n[0]:>5}  player-car rows {n[1]}")
    for table in ("race_state", "session_participant"):
        idxs = [r[0] for r in _rows(cur, f"SELECT DISTINCT vehicle_idx FROM {table} WHERE session_uid = %s", (session_uid,))]
        print(f"  {table:<22} vehicle_idx {idxs} (player dataset)")
    print("\n  car  laps  history  lapdata  both-disagree  start-tyre  pitted  stints(history)        result laps")
    for row in _rows(
        cur,
        "SELECT l.vehicle_idx, count(*), count(l.lap_time_ms), count(l.last_lap_time_ms), "
        "count(*) FILTER (WHERE l.lap_time_ms IS NOT NULL AND l.last_lap_time_ms IS NOT NULL AND l.lap_time_ms <> l.last_lap_time_ms), "
        "count(l.compound_actual_start), count(*) FILTER (WHERE l.pitted = 1), "
        "(SELECT string_agg(coalesce(s.end_lap::text, 'now') || ':' || s.compound_actual, ' ' ORDER BY s.stint_idx) "
        "   FROM opponent_stint s WHERE s.session_uid = l.session_uid AND s.vehicle_idx = l.vehicle_idx AND s.source = 'history'), "
        "(SELECT r.num_laps FROM opponent_result r WHERE r.session_uid = l.session_uid AND r.vehicle_idx = l.vehicle_idx) "
        "FROM opponent_lap l WHERE l.session_uid = %s GROUP BY l.session_uid, l.vehicle_idx ORDER BY 1",
        (session_uid,),
    ):
        print(f"  {row[0]:>3}  {row[1]:>4}  {row[2]:>7}  {row[3]:>7}  {row[4]:>13}  {row[5]:>10}  {row[6]:>6}  {str(row[7] or '-'):<22} {row[8] if row[8] is not None else '-'}")
    cur.close()
    conn.close()


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scratch")
    s.add_argument("--keep", action="store_true", help="keep the scratch database for inspection")
    sub.add_parser("migrate")
    a = sub.add_parser("audit")
    a.add_argument("--session", type=int)
    args = ap.parse_args(argv)
    if args.cmd == "scratch":
        return 0 if scratch(args.keep) else 1
    if args.cmd == "migrate":
        migrate()
        return 0
    audit(args.session)
    return 0


if __name__ == "__main__":
    sys.exit(main())
