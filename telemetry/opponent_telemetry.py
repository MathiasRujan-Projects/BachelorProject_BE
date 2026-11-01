"""All other cars' race data (F1 26): lap times, compounds, tyre ages, pit stops, stint histories.

A dataset logically separate from the player-car telemetry. The same recording process
(UDP listener -> TelemetryPgSink) fills both, but opponent rows go only to the opponent_*
tables (database/11_opponent_telemetry.sql):

  opponent_participant  roster per session (AI flag, team, the car's telemetry setting)
  opponent_lap          one row per car per completed lap, merged from two sources:
                          Lap Data (packet 2) at the line crossing: last lap time, position,
                          pit stops, compound / tyre age at the start and end of the lap
                          Session History (packet 11): lap and sector times, validity flags
  opponent_stint        tyre stints from Session History (source 'history', updated during
                        the race) and Final Classification (source 'classification', at the end)
  opponent_result       final classification per car

The player car (header m_playerCarIndex) is never written here; the database rejects it as
well. Nothing in the player pipeline (lap_builder, feature_builder, strategy models) reads
these tables: opponent data enters an analysis only through an explicit call such as
load_opponent_laps().

Rows are emitted on change only (a lap completes, the history of a car changes, a new
roster or classification), never per frame, and upserted, so a race cut short keeps every
lap recorded up to that point.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

OPPONENT_SCHEMA_FILE = "database/11_opponent_telemetry.sql"

# Lap Data m_resultStatus: 0 invalid, 1 inactive (empty slots); 3 finished.
_RESULT_ACTIVE_MIN = 2
_RESULT_FINISHED = 3

STINT_SOURCE_HISTORY = "history"
STINT_SOURCE_CLASSIFICATION = "classification"


@dataclass(frozen=True)
class OpponentTable:
    name: str
    key: Tuple[str, ...]
    cols: Tuple[str, ...]
    # merge: a NULL in a new row keeps the stored value (two packets fill one row);
    # otherwise the new row replaces the stored one.
    merge: bool


OPPONENT_TABLES: Dict[str, OpponentTable] = {
    t.name: t
    for t in (
        OpponentTable(
            "opponent_participant",
            ("session_uid", "vehicle_idx"),
            ("ai_controlled", "driver_id", "team_id", "race_number", "nationality", "display_name", "your_telemetry"),
            merge=False,
        ),
        OpponentTable(
            "opponent_lap",
            ("session_uid", "vehicle_idx", "lap_number"),
            (
                "lap_time_ms",
                "sector1_ms",
                "sector2_ms",
                "sector3_ms",
                "lap_valid_flags",
                "last_lap_time_ms",
                "session_time_end",
                "position_end",
                "num_pit_stops_end",
                "pitted",
                "result_status_end",
                "compound_actual_start",
                "compound_visual_start",
                "tyre_age_start",
                "compound_actual_end",
                "compound_visual_end",
                "tyre_age_end",
            ),
            merge=True,
        ),
        OpponentTable(
            "opponent_stint",
            ("session_uid", "vehicle_idx", "source", "stint_idx"),
            ("end_lap", "compound_actual", "compound_visual"),
            merge=False,
        ),
        OpponentTable(
            "opponent_result",
            ("session_uid", "vehicle_idx"),
            (
                "position",
                "num_laps",
                "grid_position",
                "points",
                "num_pit_stops",
                "result_status",
                "result_reason",
                "best_lap_time_ms",
                "total_race_time_s",
                "penalties_time_s",
                "num_penalties",
                "num_tyre_stints",
            ),
            merge=False,
        ),
    )
}


# The tyre a car started a lap on is sampled at the line, so a flashback into the lap
# leaves it standing; everything else on the row was recorded later.
_LAP_START_COLS = ("compound_actual_start", "compound_visual_start", "tyre_age_start")
_LAP_UNDONE_COLS = tuple(c for c in OPPONENT_TABLES["opponent_lap"].cols if c not in _LAP_START_COLS)

# Parameters (session_uid, vehicle_idx, lap the car is on after the flashback).
REWIND_DELETE_SQL = "DELETE FROM opponent_lap WHERE session_uid = %s AND vehicle_idx = %s AND lap_number > %s"
REWIND_CLEAR_SQL = (
    "UPDATE opponent_lap SET "
    + ", ".join(f"{c} = NULL" for c in _LAP_UNDONE_COLS)
    + ", updated_at = now() WHERE session_uid = %s AND vehicle_idx = %s AND lap_number = %s"
)


def upsert_sql(table: str) -> str:
    t = OPPONENT_TABLES[table]
    cols = t.key + t.cols
    values = ", ".join(f"%({c})s" for c in cols)
    if t.merge:
        sets = [f"{c} = COALESCE(EXCLUDED.{c}, {t.name}.{c})" for c in t.cols]
    else:
        sets = [f"{c} = EXCLUDED.{c}" for c in t.cols]
    sets.append("updated_at = now()")
    return (
        f"INSERT INTO {t.name} ({', '.join(cols)}) VALUES ({values}) "
        f"ON CONFLICT ({', '.join(t.key)}) DO UPDATE SET {', '.join(sets)}"
    )


def full_row(table: str, row: Dict[str, Any]) -> Dict[str, Any]:
    """Every column of ``table`` bound (absent ones as NULL)."""
    t = OPPONENT_TABLES[table]
    return {c: row.get(c) for c in t.key + t.cols}


PendingKey = Tuple[str, Tuple[Any, ...]]


def merge_pending(pending: Dict[PendingKey, Dict[str, Any]], table: str, row: Dict[str, Any]) -> None:
    """Buffer a row until the next flush; rows with the same key collapse into one."""
    t = OPPONENT_TABLES[table]
    key = (table, tuple(row[c] for c in t.key))
    old = pending.get(key)
    if old is None or not t.merge:
        pending[key] = dict(row)
        return
    pending[key] = {**old, **{k: v for k, v in row.items() if v is not None}}


def rewind_pending(pending: Dict[PendingKey, Dict[str, Any]], uid: int, laps: Dict[int, int]) -> None:
    """REWIND_DELETE_SQL / REWIND_CLEAR_SQL applied to rows not yet written."""
    for key in list(pending):
        table, (row_uid, idx, *rest) = key
        if table != "opponent_lap" or row_uid != uid or idx not in laps:
            continue
        lap = rest[0]
        if lap > laps[idx]:
            del pending[key]
        elif lap == laps[idx]:
            pending[key] = {c: v for c, v in pending[key].items() if c not in _LAP_UNDONE_COLS}


@dataclass
class _CarLap:
    lap: int
    # The tracker saw this lap begin (line crossing or lap 1), so start tyre and pitted are known.
    observed_start: bool
    start: Optional[Tuple[int, int, int]]
    pitted: bool
    finished: bool = False
    last_emitted_ms: Optional[int] = None
    # Session time the car was first seen in the pit lane this lap; decides whether the
    # pit still happened after a flashback.
    pit_at: Optional[float] = None


class OpponentTracker:
    """Turns parsed packets into opponent rows. Not thread-safe; owned by the sink worker."""

    def __init__(self) -> None:
        self._uid: Optional[int] = None
        self._cars: Dict[int, _CarLap] = {}
        # Completed laps per car, for a flashback back into one of them.
        self._done: Dict[int, Dict[int, _CarLap]] = {}
        self._status: Dict[int, Tuple[int, int, int]] = {}
        self._history_laps: Dict[int, Dict[int, Tuple]] = {}
        self._history_stints: Dict[int, Dict[int, Tuple]] = {}
        self._sigs: Dict[Tuple[str, int], Tuple] = {}
        self._rewinding = False
        self._rewind_to: Optional[float] = None
        self._rewound: Dict[int, int] = {}

    def reset_session(self, uid: int, target_time: Optional[float] = None) -> None:
        """After a flashback to ``target_time``: resend the full history, resync every car at the next Lap Data."""
        if self._uid == uid:
            self._history_laps.clear()
            self._history_stints.clear()
            self._sigs.clear()
            self._rewinding = True
            self._rewind_to = target_time

    def take_rewound(self) -> Dict[int, int]:
        """Cars still racing after the last flashback -> the lap each is on. Returned once."""
        out, self._rewound = self._rewound, {}
        return out

    def _session(self, uid: int) -> None:
        if self._uid != uid:
            self.__init__()
            self._uid = uid

    def observe(self, parsed: Dict[str, Any], uid: Optional[int]) -> List[Tuple[str, Dict[str, Any]]]:
        """Opponent rows for one parsed packet. ``uid`` is the session uid as stored in Postgres."""
        if not uid:
            return []
        try:
            player = int(parsed.get("player_car_index"))
        except (TypeError, ValueError):
            return []
        self._session(uid)
        out: List[Tuple[str, Dict[str, Any]]] = []
        if isinstance(parsed.get("cars_compounds"), list):
            self._observe_status(parsed["cars_compounds"], player)
        if isinstance(parsed.get("cars_progress"), list):
            out += self._observe_laps(parsed["cars_progress"], player, uid, parsed.get("session_time"))
        if isinstance(parsed.get("session_history"), dict):
            out += self._observe_history(parsed["session_history"], player, uid)
        if isinstance(parsed.get("final_classification"), dict):
            out += self._observe_classification(parsed["final_classification"], player, uid)
        if isinstance(parsed.get("participants"), list):
            out += self._observe_participants(parsed, player, uid)
        return out

    def _observe_status(self, cars: Iterable[Dict[str, Any]], player: int) -> None:
        for c in cars:
            idx = c.get("index")
            if idx is None or idx == player or c.get("tyres_age_laps") is None:
                continue
            actual = int(c.get("tyre_compound_actual") or 0)
            if actual == 0:
                continue
            status = (actual, int(c.get("tyre_compound_visual") or 0), int(c["tyres_age_laps"]))
            self._status[int(idx)] = status
            # Tyre age counts up at the line: the lap's start tyre is the first sample after it.
            st = self._cars.get(int(idx))
            if st is not None and st.observed_start and st.start is None:
                st.start = status

    def _lap_row(
        self, uid: int, idx: int, lap: int, car: Dict[str, Any], st: _CarLap, session_time: Any
    ) -> Dict[str, Any]:
        end = self._status.get(idx)
        start = st.start
        last_ms = int(car.get("last_lap_time_ms") or 0)
        if st.observed_start:
            pitted: Optional[int] = 1 if st.pitted else 0
        else:
            pitted = 1 if st.pitted else None
        return {
            "session_uid": uid,
            "vehicle_idx": idx,
            "lap_number": lap,
            "last_lap_time_ms": last_ms if last_ms > 0 else None,
            "session_time_end": session_time,
            "position_end": car.get("position") or None,
            "num_pit_stops_end": car.get("num_pit_stops"),
            "pitted": pitted,
            "result_status_end": car.get("result_status"),
            "compound_actual_start": start[0] if start else None,
            "compound_visual_start": start[1] if start else None,
            "tyre_age_start": start[2] if start else None,
            "compound_actual_end": end[0] if end else None,
            "compound_visual_end": end[1] if end else None,
            "tyre_age_end": end[2] if end else None,
        }

    def _rewound_lap(
        self, idx: int, lap: int, st: Optional[_CarLap], pitting: bool, t: Optional[float]
    ) -> _CarLap:
        """The car's lap state right after a flashback into ``lap``.

        The start of the lap was seen before the rewind point, so the start tyre stands; a pit
        stands only if the car entered the pit lane before the rewind point.
        """
        done = self._done.get(idx, {})
        prev = st if st is not None and st.lap == lap else done.get(lap)
        self._done[idx] = {n: v for n, v in done.items() if n < lap}
        target = self._rewind_to
        if prev is None or target is None:
            return _CarLap(lap, False, prev.start if prev else None, pitting, pit_at=t if pitting else None)
        pit_at = prev.pit_at if prev.pit_at is not None and prev.pit_at <= target else None
        if pit_at is None and pitting:
            pit_at = t
        return _CarLap(lap, prev.observed_start, prev.start, pit_at is not None, pit_at=pit_at)

    def _observe_laps(
        self, cars: Iterable[Dict[str, Any]], player: int, uid: int, session_time: Any
    ) -> List[Tuple[str, Dict[str, Any]]]:
        out: List[Tuple[str, Dict[str, Any]]] = []
        rewinding, self._rewinding = self._rewinding, False
        t = float(session_time) if session_time is not None else None
        for c in cars:
            idx = c.get("index")
            if idx is None or idx == player:
                continue
            idx = int(idx)
            status = int(c.get("result_status") or 0)
            if status < _RESULT_ACTIVE_MIN:
                continue
            lap = int(c.get("current_lap_num") or 0)
            if lap <= 0:
                continue
            pitting = int(c.get("pit_status") or 0) != 0
            st = self._cars.get(idx)
            if rewinding and status < _RESULT_FINISHED:
                self._cars[idx] = self._rewound_lap(idx, lap, st, pitting, t)
                self._rewound[idx] = lap
                continue
            if st is None or lap < st.lap:
                # First sight of the car, or a flashback into an earlier lap. The start of a lap
                # in progress was not seen: its start tyre and pitted flag stay NULL here, and the
                # upsert keeps what was stored before the flashback.
                first = st is None and lap == 1
                self._cars[idx] = _CarLap(lap, first, None, pitting and first, pit_at=t if pitting and first else None)
                continue
            if lap > st.lap:
                row = self._lap_row(uid, idx, lap - 1, c, st, session_time)
                if lap > st.lap + 1:
                    # Laps were missed: the start of lap - 1 was not seen.
                    row.update(compound_actual_start=None, compound_visual_start=None, tyre_age_start=None, pitted=None)
                out.append(("opponent_lap", row))
                self._done.setdefault(idx, {})[st.lap] = st
                self._cars[idx] = _CarLap(
                    lap, True, None, pitting, last_emitted_ms=row["last_lap_time_ms"], pit_at=t if pitting else None
                )
                continue
            if pitting and not st.pitted:
                st.pit_at = t
            st.pitted = st.pitted or pitting
            # Some games stop counting laps at the flag: the final lap then completes without an increment.
            if int(c.get("result_status") or 0) == _RESULT_FINISHED and not st.finished:
                st.finished = True
                last_ms = int(c.get("last_lap_time_ms") or 0)
                if last_ms > 0 and last_ms != st.last_emitted_ms:
                    row = self._lap_row(uid, idx, lap, c, st, session_time)
                    out.append(("opponent_lap", row))
                    st.last_emitted_ms = last_ms
        return out

    def _changed(self, kind: str, idx: int, sig: Tuple) -> bool:
        if self._sigs.get((kind, idx)) == sig:
            return False
        self._sigs[(kind, idx)] = sig
        return True

    def _observe_history(self, sh: Dict[str, Any], player: int, uid: int) -> List[Tuple[str, Dict[str, Any]]]:
        idx = int(sh.get("car_idx", player))
        if idx == player:
            return []
        out: List[Tuple[str, Dict[str, Any]]] = []
        seen_laps = self._history_laps.setdefault(idx, {})
        for lap in sh.get("laps") or []:
            sig = (lap["lap_time_ms"], lap["sector1_ms"], lap["sector2_ms"], lap["sector3_ms"], lap["lap_valid_flags"])
            if seen_laps.get(lap["lap_number"]) == sig:
                continue
            seen_laps[lap["lap_number"]] = sig
            out.append(("opponent_lap", {"session_uid": uid, "vehicle_idx": idx, **lap}))
        seen_stints = self._history_stints.setdefault(idx, {})
        for s in sh.get("stints") or []:
            sig = (s["end_lap"], s["compound_actual"], s["compound_visual"])
            if seen_stints.get(s["stint_idx"]) == sig:
                continue
            seen_stints[s["stint_idx"]] = sig
            out.append(
                ("opponent_stint", {"session_uid": uid, "vehicle_idx": idx, "source": STINT_SOURCE_HISTORY, **s})
            )
        return out

    def _observe_classification(
        self, fc: Dict[str, Any], player: int, uid: int
    ) -> List[Tuple[str, Dict[str, Any]]]:
        out: List[Tuple[str, Dict[str, Any]]] = []
        cols = OPPONENT_TABLES["opponent_result"].cols
        for car in fc.get("cars") or []:
            idx = int(car["vehicle_idx"])
            if idx == player:
                continue
            row = {"session_uid": uid, "vehicle_idx": idx, **{c: car.get(c) for c in cols}}
            stints = tuple((s["end_lap"], s["compound_actual"], s["compound_visual"]) for s in car.get("stints") or [])
            if not self._changed("classification", idx, (tuple(row.values()), stints)):
                continue
            out.append(("opponent_result", row))
            for s in car.get("stints") or []:
                out.append(
                    (
                        "opponent_stint",
                        {"session_uid": uid, "vehicle_idx": idx, "source": STINT_SOURCE_CLASSIFICATION, **s},
                    )
                )
        return out

    def _observe_participants(
        self, parsed: Dict[str, Any], player: int, uid: int
    ) -> List[Tuple[str, Dict[str, Any]]]:
        out: List[Tuple[str, Dict[str, Any]]] = []
        num_active = parsed.get("participants_num_active")
        for p in parsed.get("participants") or []:
            idx = int(p.get("vehicle_idx", -1))
            if idx < 0 or idx == player or (num_active is not None and idx >= int(num_active)):
                continue
            name = p.get("name")
            row = {
                "session_uid": uid,
                "vehicle_idx": idx,
                "ai_controlled": bool(p.get("ai_controlled")),
                "driver_id": p.get("driver_id"),
                "team_id": p.get("team_id"),
                "race_number": p.get("race_number"),
                "nationality": p.get("nationality"),
                "display_name": name[:64] if isinstance(name, str) and name.strip() else None,
                "your_telemetry": p.get("your_telemetry"),
            }
            if self._changed("participant", idx, tuple(row.values())):
                out.append(("opponent_participant", row))
        return out


def load_opponent_laps(conn: Any, session_uid: int) -> List[Dict[str, Any]]:
    """Opponent laps of one session, for explicit (opt-in) analyses only."""
    cols = OPPONENT_TABLES["opponent_lap"].key + OPPONENT_TABLES["opponent_lap"].cols
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT {', '.join(cols)} FROM opponent_lap WHERE session_uid = %s ORDER BY vehicle_idx, lap_number",
            (session_uid,),
        )
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        cur.close()


def opponent_tables_present(names: Sequence[str]) -> bool:
    return set(OPPONENT_TABLES) <= set(names)
