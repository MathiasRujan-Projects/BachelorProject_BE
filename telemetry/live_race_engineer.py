"""
PHASE 4.1 — Live Lap Race Engineer (orchestration).

Does not run ML/Decision on UDP ticks.

Completed-lap trigger (unchanged)::

    time of lap L = first race_state row with lap_number = L+1
    and last_lap_time > 500.

In-lap pulse (every 20s by default): reads FastAPI /telemetry so a broken
wing on this lap can be boxed at the end of THIS lap, not the next one.
That pulse does not call ML or the Decision Engine.

CLI (from the Backend directory)::

    python -m telemetry.live_race_engineer
    python -m telemetry.live_race_engineer --session-uid 6150552979700733157
    python -m telemetry.live_race_engineer --session-uid 6150552979700733157 --from-lap 24 --once

UDP ingestion stays in the FastAPI process. Completed-lap and in-lap analysis
both poll ``GET /telemetry`` on the FastAPI process (file hand-offs such as
``race_brief.json`` are written locally; optional Postgres is behind
``F1_PG_ENABLED`` in the API process, not a separate poll target for this loop).

Session recovery stays in this module. A missing telemetry packet is not a
new session and not a flashback. A red flag, a restart and a real session
change are. Session lifecycle is written only by the API process. This loop
reads ``session_lifecycle`` from the ``/telemetry`` payload and does not
record a session. Phase 5 remains the only optional BOX/STAY_OUT authority: a
skipped lap is not decided.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Protocol, Sequence

from telemetry.decision_engine import EngineConfig, GapContext, Predictions, decide
from telemetry.decision_replay import load_gap_map
from telemetry.feature_builder import process_session_txn as upsert_features
from telemetry.lap_builder import (
    _MIN_LAST_LAP_TIME_MS,
    connect,
    find_backend_dir,
    process_session_txn as upsert_laps,
)
from telemetry.live_message_feed import clear_live_messages, publish_live_message
from telemetry.pit_instruction import append_box_reminder
from telemetry.radio_orchestrator import orchestrate
from telemetry.race_brief import (
    clear_brief,
    commit_radio,
    plan_radio,
    plan_track_decision,
    plan_track_radio,
    read_brief,
    rewind_brief,
)
from telemetry.sc_strategy import (
    decide_under_track_status,
    period_for_event,
    unavailable as track_unavailable,
)
from telemetry.radio_importance import gap_behind_ms, observed_driver_controls
from telemetry.ml_models import (
    ENGINE_MODEL,
    MLSample,
    build_samples,
    extract_features,
    filter_valid,
    fit_bundle,
    predict_bundle,
)
from telemetry.pg_sink import to_pg_session_uid
from telemetry.pit_context import PitContext, load_pit_context
from telemetry.pit_loss import session_pit_loss
from telemetry.fresh_pace import load_excluding as load_fresh_pace_excluding
from telemetry.next_stint import load_excluding as load_next_stint_excluding
from telemetry.pit_window import load_for_model as load_pit_window
from telemetry.setup_advisor import SetupAdvisor
from telemetry.snapshot_recorder import SnapshotRecorder, capture_decision_snapshot
from telemetry.shadow_strategy_worker import ShadowStrategyWorker
from telemetry.race_engineer_message import (
    PRED_UNAVAILABLE,
    format_inlap_race_engineer_message,
    format_race_engineer_message,
    repair_box_reasons,
)
from telemetry.race_state import (
    LapSnapshot,
    build_race_state,
    set_race_start_rule,
    snapshots_from_db,
)
from telemetry.strategy_model import fit_prior, forecast
from telemetry.red_flag_strategy import decide_under_red_flag
from telemetry.red_flag_strategy import unavailable as red_unavailable
from telemetry.track_position import Car, cars_from_progress
from telemetry.track_status import TrackEvent, TrackStatusWatcher, is_telemetry_gap
from telemetry.live_diagnostics import (
    JsonlLog,
    build_lap_record,
    default_log_root,
    diagnostics_enabled,
    write_lap,
)
from telemetry.stint_timeline import stint_timeline
from telemetry.strategy_sim import (
    brief_forecast,
    brief_strategy,
    build_new_plan_event,
    damage_for,
    engineer_model_name,
    fit_damage_cost,
    is_real_tyre_stop,
    load_lap_wing_damage,
    new_plan_radio_line,
    session_total_laps,
    simulate,
)

logger = logging.getLogger("telemetry.live_race_engineer")

# Same player car as the validated historical pipeline.
DEFAULT_VEHICLE_IDX = 21
DEFAULT_POLL_S = 1.0
DEFAULT_LIVE_PULSE_S = 20.0
DEFAULT_TELEMETRY_URL = "http://127.0.0.1:8000/telemetry"
# race_state.RACE_START_RULES. "off" = phase5_v2 as validated; "standing_start" is pending review.
LIVE_RACE_START_RULE = "off"
# Polls to wait for an official lap time before skipping that lap.
# At the default one-second poll this is about eight seconds: long enough
# for the lap builder to commit, short enough that a red-flag hole cannot
# stall the rest of the race.
LAP_RECORD_WAIT_POLLS = 8
# A lower completed-lap reading must repeat before it is a flashback.
# One empty or older read is a telemetry gap.
FLASHBACK_CONFIRM_POLLS = 2


# ---------------------------------------------------------------------------
# Progress (idempotency). File-backed; no new DB table.
# ---------------------------------------------------------------------------


class ProgressStore:
    def get(self, session_uid: int, vehicle_idx: int) -> Optional[int]:
        raise NotImplementedError

    def set(self, session_uid: int, vehicle_idx: int, lap: int) -> None:
        raise NotImplementedError


class MemoryProgress(ProgressStore):
    def __init__(self) -> None:
        self._data: dict[tuple[int, int], int] = {}

    def get(self, session_uid: int, vehicle_idx: int) -> Optional[int]:
        return self._data.get((session_uid, vehicle_idx))

    def set(self, session_uid: int, vehicle_idx: int, lap: int) -> None:
        self._data[(session_uid, vehicle_idx)] = int(lap)


class JsonFileProgress(ProgressStore):
    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"sessions": {}}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"sessions": {}}

    def _key(self, session_uid: int, vehicle_idx: int) -> str:
        return f"{session_uid}:{vehicle_idx}"

    def get(self, session_uid: int, vehicle_idx: int) -> Optional[int]:
        sessions = self._load().get("sessions") or {}
        row = sessions.get(self._key(session_uid, vehicle_idx))
        if not isinstance(row, dict):
            return None
        lap = row.get("last_processed_lap")
        return int(lap) if lap is not None else None

    def set(self, session_uid: int, vehicle_idx: int, lap: int) -> None:
        payload = self._load()
        sessions = payload.setdefault("sessions", {})
        sessions[self._key(session_uid, vehicle_idx)] = {
            "session_uid": str(session_uid),
            "vehicle_idx": vehicle_idx,
            "last_processed_lap": int(lap),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def default_progress_path() -> Path:
    return find_backend_dir() / "models" / "phase4" / "live_progress.json"


# ---------------------------------------------------------------------------
# Lap data ports
# ---------------------------------------------------------------------------


class LapDataPort(Protocol):
    session_uid: int
    vehicle_idx: int

    def newest_completed_lap(self) -> Optional[int]:
        ...

    def refresh_tables(self) -> None:
        ...

    def snapshots(self) -> Sequence[LapSnapshot]:
        ...

    def gap_for(self, lap_number: int) -> GapContext:
        ...

    def discard_laps_after(self, lap_number: int) -> int:
        ...


def completed_lap_from_race_state(conn, session_uid: int, vehicle_idx: int) -> Optional[int]:
    """Newest L whose official time is on race_state rows with lap_number = L+1.

    Same threshold as ``lap_builder._MIN_LAST_LAP_TIME_MS``.
    """
    sql = """
    SELECT MAX(lap_number) - 1
    FROM race_state
    WHERE session_uid = %s
      AND vehicle_idx = %s
      AND lap_number >= 2
      AND last_lap_time > %s
    """
    with conn.cursor() as cur:
        cur.execute(sql, (session_uid, vehicle_idx, _MIN_LAST_LAP_TIME_MS))
        row = cur.fetchone()
    if not row or row[0] is None:
        return None
    return int(row[0])


def timed_lap_in_table(conn, session_uid: int, vehicle_idx: int, lap_number: int) -> bool:
    sql = """
    SELECT lap_time_ms
    FROM lap
    WHERE session_uid = %s AND vehicle_idx = %s AND lap_number = %s
    """
    with conn.cursor() as cur:
        cur.execute(sql, (session_uid, vehicle_idx, lap_number))
        row = cur.fetchone()
    return bool(row and row[0] is not None)


DISCOVER_LATEST_SQL = """
    SELECT session_uid
    FROM race_state
    WHERE lap_number >= 1
    ORDER BY created_at DESC
    LIMIT 1
    """


def discover_latest_session_uid(conn) -> Optional[int]:
    with conn.cursor() as cur:
        cur.execute(DISCOVER_LATEST_SQL)
        row = cur.fetchone()
    return int(row[0]) if row and row[0] is not None else None


def live_identity(telemetry: Optional[dict[str, Any]]) -> tuple[Optional[int], Optional[int]]:
    """Signed session_uid and player_car_index from FastAPI /telemetry. 0 is a valid car index."""
    if not telemetry:
        return None, None
    uid = to_pg_session_uid(telemetry.get("session_uid"))
    if uid == 0:
        uid = None
    if uid is None:
        return None, None
    vid: Optional[int] = None
    raw_vid = telemetry.get("player_car_index")
    if raw_vid is not None and raw_vid != "":
        try:
            vid = int(raw_vid)
        except (TypeError, ValueError):
            vid = None
    return uid, vid


def resolve_watch_target(
    *,
    cli_session_uid: Optional[int],
    cli_vehicle_idx: Optional[int],
    telemetry: Optional[dict[str, Any]],
    db_session_uid: Optional[int],
    default_vehicle_idx: int = DEFAULT_VEHICLE_IDX,
) -> tuple[Optional[int], int]:
    """Prefer the live UDP session/car; fall back to latest Timescale row, then historical default 21."""
    live_uid, live_vid = live_identity(telemetry)
    if cli_session_uid is not None:
        uid = cli_session_uid
    elif live_uid is not None:
        uid = live_uid
    else:
        uid = db_session_uid
    if cli_vehicle_idx is not None:
        vid = cli_vehicle_idx
    elif live_vid is not None:
        vid = live_vid
    else:
        vid = default_vehicle_idx
    return uid, vid


def lifecycle_phase_from_telemetry(telemetry: Optional[dict[str, Any]]) -> Optional[str]:
    """Phase the API already published on GET /telemetry.

    This process does not write session lifecycle. A missing block is not a
    phase, and the value is not copied into this process's lifecycle object.
    """
    if not isinstance(telemetry, dict):
        return None
    block = telemetry.get("session_lifecycle")
    if not isinstance(block, dict):
        return None
    phase = block.get("phase")
    if not isinstance(phase, str) or not phase:
        return None
    return phase


class DbLapSource:
    """Live/historical Postgres. Rebuilds ``lap`` / ``lap_feature`` via existing builders."""

    def __init__(self, session_uid: int, vehicle_idx: int = DEFAULT_VEHICLE_IDX) -> None:
        self.session_uid = int(session_uid)
        self.vehicle_idx = int(vehicle_idx)
        self._gaps: dict[tuple[int, int, int], GapContext] = {}
        self._total_laps: Optional[int] = None
        self._rule_inputs: Optional[dict[str, Optional[int]]] = None

    def session_rule_inputs(self) -> dict[str, Optional[int]]:
        """Session type and track. Weather comes from the live session packet."""
        if self._rule_inputs is None:
            from telemetry.lap_builder import connect

            kind: Optional[int] = None
            track: Optional[int] = None
            conn = connect()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT session_type, track_id FROM session WHERE session_uid = %s",
                        (self.session_uid,),
                    )
                    row = cur.fetchone()
                if row:
                    kind = int(row[0]) if row[0] is not None else None
                    track = int(row[1]) if row[1] is not None else None
            finally:
                conn.close()
            self._rule_inputs = {"session_type": kind, "track_id": track}
        return self._rule_inputs

    def total_laps(self) -> Optional[int]:
        # Re-read each completed lap. A cached value would keep a short race's
        # distance after the session packet is updated.
        self._total_laps = session_total_laps(self.session_uid)
        return self._total_laps

    def wing_by_lap(self) -> dict[int, float]:
        wing = load_lap_wing_damage(self.session_uid)
        return {lap: w.max_pct for (_uid, vid, lap), w in wing.items() if vid == self.vehicle_idx}

    def newest_completed_lap(self) -> Optional[int]:
        conn = connect()
        try:
            return completed_lap_from_race_state(conn, self.session_uid, self.vehicle_idx)
        finally:
            conn.close()

    def refresh_tables(self) -> None:
        upsert_laps(self.session_uid)
        upsert_features(self.session_uid)
        conn = connect()
        try:
            self._gaps = load_gap_map(conn)
        finally:
            conn.close()

    def snapshots(self) -> Sequence[LapSnapshot]:
        snaps = snapshots_from_db(self.session_uid)
        return [s for s in snaps if s.vehicle_idx == self.vehicle_idx]

    def gap_for(self, lap_number: int) -> GapContext:
        return self._gaps.get(
            (self.session_uid, self.vehicle_idx, lap_number),
            GapContext(),
        )

    def lap_has_time(self, lap_number: int) -> bool:
        conn = connect()
        try:
            return timed_lap_in_table(conn, self.session_uid, self.vehicle_idx, lap_number)
        finally:
            conn.close()

    def discard_laps_after(self, lap_number: int) -> int:
        """Built laps a flashback took back. lap_feature rows go with them (ON DELETE CASCADE)."""
        conn = connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM lap WHERE session_uid = %s AND vehicle_idx = %s AND lap_number > %s",
                    (self.session_uid, self.vehicle_idx, lap_number),
                )
                return cur.rowcount or 0
        finally:
            conn.close()

    def pit_context(self, lap_number: int) -> Optional[PitContext]:
        conn = connect()
        try:
            return load_pit_context(conn, self.session_uid, self.vehicle_idx, lap_number)
        finally:
            conn.close()


class MemoryLapSource:
    """Harness: feed completed laps in order without starting the game."""

    def __init__(
        self,
        snapshots: Sequence[LapSnapshot],
        *,
        session_uid: int,
        vehicle_idx: int = DEFAULT_VEHICLE_IDX,
        gaps: Optional[dict[int, GapContext]] = None,
        total_laps: Optional[int] = None,
        wing: Optional[dict[int, float]] = None,
        pit_contexts: Optional[dict[int, PitContext]] = None,
    ) -> None:
        self.session_uid = session_uid
        self.vehicle_idx = vehicle_idx
        self._all = list(snapshots)
        self.completed: list[int] = []
        self.discarded_after: list[int] = []
        self.gaps = gaps or {}
        self.refresh_calls = 0
        self.fail_refresh = False
        self.fail_newest = False
        self.hide_completed = False
        self._total_laps = total_laps
        self.wing = wing or {}
        self.pit_contexts = pit_contexts or {}

    def total_laps(self) -> Optional[int]:
        return self._total_laps

    def wing_by_lap(self) -> dict[int, float]:
        return dict(self.wing)

    def pit_context(self, lap_number: int) -> Optional[PitContext]:
        return self.pit_contexts.get(lap_number)

    def complete(self, lap_number: int) -> None:
        if lap_number not in self.completed:
            self.completed.append(int(lap_number))

    def newest_completed_lap(self) -> Optional[int]:
        if self.fail_newest:
            raise RuntimeError("completed-lap read failed")
        if self.hide_completed:
            return None
        return max(self.completed) if self.completed else None

    def flashback_to(self, lap_number: int) -> None:
        """The game rewound into ``lap_number``: later completions are gone."""
        self.completed = [n for n in self.completed if n < lap_number]

    def discard_laps_after(self, lap_number: int) -> int:
        self.discarded_after.append(int(lap_number))
        return 0

    def refresh_tables(self) -> None:
        self.refresh_calls += 1
        if self.fail_refresh:
            raise RuntimeError("forced refresh failure")

    def snapshots(self) -> Sequence[LapSnapshot]:
        return list(self._all)

    def gap_for(self, lap_number: int) -> GapContext:
        return self.gaps.get(lap_number, GapContext())

    def lap_has_time(self, lap_number: int) -> bool:
        for s in self._all:
            if s.lap_number == lap_number and s.vehicle_idx == self.vehicle_idx:
                return s.lap_time_ms is not None
        return False


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


@dataclass
class ProcessResult:
    lap_number: int
    history_max_lap: int
    state: dict[str, Any]
    decision: dict[str, Any]
    message: str
    prediction_error: Optional[str] = None
    radio: Optional[dict[str, Any]] = None
    strategy: Optional[dict[str, Any]] = None
    forecast: Optional[dict[str, Any]] = None
    new_plan_event: Optional[dict[str, Any]] = None


def fetch_live_telemetry(url: str = DEFAULT_TELEMETRY_URL) -> Optional[dict[str, Any]]:
    """Live UDP snapshot from FastAPI. Not a DB read and not an UDP-tick ML call."""
    try:
        with urllib.request.urlopen(url, timeout=2.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None
    return payload if isinstance(payload, dict) else None


def current_live_lap(telemetry: dict[str, Any]) -> Optional[int]:
    from telemetry.formation_hold import effective_live_race_lap

    return effective_live_race_lap(telemetry)


def _num(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _position_of(payload: Any) -> Optional[int]:
    """End-of-lap position from race state, or the live car position."""
    if not isinstance(payload, dict):
        return None
    raw = payload.get("position")
    if isinstance(raw, dict):
        raw = raw.get("end")
    if raw is None or raw == "":
        raw = payload.get("car_position")
    try:
        pos = int(raw)
    except (TypeError, ValueError):
        return None
    return pos if pos >= 1 else None


def _in_pit(race_state: Any) -> bool:
    if not isinstance(race_state, dict):
        return False
    try:
        return int(race_state.get("pit_status") or 0) > 0
    except (TypeError, ValueError):
        return False


def player_in_pit_lane(telemetry: Optional[dict[str, Any]]) -> bool:
    """True when the player is pitting (1) or in the pit area (2) on the live packet."""
    if not isinstance(telemetry, dict):
        return False
    from telemetry.pit_exit_plan import player_race_state
    from telemetry.track_position import PIT_LANE_STATUS

    rs = player_race_state(telemetry)
    try:
        return int(rs.get("pit_status") or 0) in PIT_LANE_STATUS
    except (TypeError, ValueError):
        return False


def suppress_false_stay_out_in_pit_lane(
    telemetry: Optional[dict[str, Any]],
    result: "ProcessResult",
) -> bool:
    """Mute speech for a finish-line STAY_OUT while the car is in the pit lane but has not stopped.

    Processed replay marks ``pit_this_lap`` on the completed row and sets ``pit_status`` on the
    live packet; those laps must still commit the brief and may speak. Live
    Hungaroring-style crossings increment the lap counter in the pit lane before
    ``num_pit_stops`` moves.
    """
    if not player_in_pit_lane(telemetry):
        return False
    state = result.state if isinstance(result.state, dict) else {}
    if state.get("is_pit_lap"):
        return False
    decision = result.decision if isinstance(result.decision, dict) else {}
    if decision.get("action") != "STAY_OUT":
        return False
    strategy = result.strategy if isinstance(result.strategy, dict) else {}
    if strategy.get("call_reason") == "window_hysteresis":
        return True
    radio = result.radio if isinstance(result.radio, dict) else {}
    line = str(radio.get("radio_line") or "").lower()
    return "staying out" in line or "understood" in line


def lap_record_disposition(
    *,
    lap: int,
    newest: int,
    waited_polls: int,
    has_record: bool,
    abandon_before: Optional[int],
    wait_budget: int = LAP_RECORD_WAIT_POLLS,
) -> str:
    """``process``, ``wait`` or ``skip`` for one completed-lap candidate.

    A lap behind a later completed lap is a hole (red flag, omitted restart
    number) and is skipped at once. The newest lap waits, but only up to
    ``wait_budget`` polls. A restart abandons the wait for laps before the
    lap racing resumed on. A lap that already has an official record is processed.
    """
    if has_record:
        return "process"
    abandoned = abandon_before is not None and lap < int(abandon_before)
    if abandoned or lap < int(newest) or waited_polls >= max(1, int(wait_budget)):
        return "skip"
    return "wait"


def drop_stale_queued_messages(
    *,
    other_than: Optional[int] = None,
    drop_actions: Optional[set[str]] = None,
    path: Optional[Path] = None,
) -> int:
    """Mark still-queued radio skipped so it cannot play after a session change.

    ``other_than`` drops every queued row when the feed belongs to a different
    session. ``drop_actions`` drops queued rows with that action in the current
    session (a green-lap BOX left queued when the red flag comes out). Played
    rows stay. Missing feed files are left uncreated.
    """
    from telemetry.live_message_feed import read_live_messages, update_playback

    feed = read_live_messages(path)
    messages = feed.get("messages") or []
    if not messages:
        return 0
    feed_uid = feed.get("session_uid")
    other_session = other_than is not None and feed_uid not in (None, str(other_than))
    if other_session:
        try:
            from telemetry.radio_session_reset import on_session_uid_changed

            on_session_uid_changed(other_than)
        except Exception:
            logger.debug("playback claims reset skipped on session change", exc_info=True)
    actions = {str(a) for a in (drop_actions or set())}
    dropped = 0
    for message in messages:
        if not isinstance(message, dict) or message.get("playback") != "queued":
            continue
        event_id = message.get("event_id")
        if not event_id:
            continue
        if other_session or str(message.get("action") or "") in actions:
            if update_playback(str(event_id), "skipped", path):
                dropped += 1
    if dropped:
        logger.info("dropped %s queued radio message(s) from an old session or a stale pit call", dropped)
    return dropped


def publish_radio(
    radio: Optional[dict[str, Any]],
    *,
    kind: str,
    clock: Callable[[], float] = time.monotonic,
    allow_speak: bool = True,
    commit_brief: bool = True,
    suppress_feed: bool = False,
) -> None:
    """Write the brief every time. Open the radio feed only when this lap should be spoken."""
    if not radio:
        return
    lap = int(radio.get("lap") or 0)
    to_commit = radio
    if isinstance(radio, dict):
        to_commit = {k: v for k, v in radio.items() if k != "mute_identical_pit_window_feed"}
    if commit_brief and kind != "strategy":
        try:
            commit_radio(to_commit)
        except Exception:
            logger.exception("could not write race brief")
            return
    feed_muted = False
    if kind == "lap_radio":
        from telemetry.radio_talk_controls import radio_muted_for_mode

        hit = {
            "code": radio.get("radio_code"),
            "score": radio.get("importance") or radio.get("score"),
        }
        feed_muted = radio_muted_for_mode(radio, hit, live_lap=radio.get("live_lap"))
    if suppress_feed or not allow_speak or feed_muted:
        logger.info("radio quiet lap=%s importance=%s code=%s", lap, radio.get("importance"), radio.get("radio_code"))
        return
    feed = radio
    if not feed.get("speak"):
        logger.info("radio quiet lap=%s importance=%s code=%s", lap, feed.get("importance"), feed.get("radio_code"))
        return
    line = str(feed.get("radio_line") or "").strip()
    if not line:
        return
    print(line, flush=True)
    logger.info("radio speak lap=%s importance=%s", lap, feed.get("importance"))
    try:
        conf = feed.get("confidence")
        plan = orchestrate(feed, kind=kind, clock=clock)
        # When GPT chose the lines, the box shows what is actually said.
        spoken = plan["text"] if plan["planner"] == "gpt" and plan["text"] else line
        spoken = append_box_reminder(spoken, feed)
        clips = list(plan.get("clips") or [])
        try:
            from telemetry.phase9_radio import supplement_box_clips

            clips.extend(supplement_box_clips(feed))
        except Exception:
            logger.exception("phase 9 pit clips were not added")
        # Clipless speak rows must be dynamic so the browser TTS path runs (build-1 race-radio.js).
        dynamic_tts = kind == "strategy" or not clips
        publish_live_message(
            lap_number=lap,
            live_lap=int(feed.get("live_lap") or lap),
            text=spoken,
            action=feed.get("action"),
            confidence=float(conf) if isinstance(conf, (int, float)) else None,
            session_uid=feed.get("session_uid"),
            vehicle_idx=feed.get("vehicle_idx"),
            kind=kind,
            importance=int(feed.get("importance") or 0),
            speak=True,
            lines=[{"who": "engineer", "text": spoken}],
            clips=clips,
            dynamic=dynamic_tts,
            planner=plan["planner"],
            event_id=feed.get("event_id") if kind == "strategy" else None,
            context={
                "radio_code": feed.get("radio_code"),
                "gap_ahead_ms": (feed.get("gaps") or {}).get("ahead_ms") if isinstance(feed.get("gaps"), dict) else None,
                "gap_behind_ms": (feed.get("gaps") or {}).get("behind_ms") if isinstance(feed.get("gaps"), dict) else None,
                "position": feed.get("position"),
                **(
                    feed.get("context")
                    if kind == "strategy" and isinstance(feed.get("context"), dict)
                    else {}
                ),
            },
        )
    except Exception:
        logger.exception("could not write radio message for UI")


def _controls_with_setup(
    telemetry: Optional[dict[str, Any]], setup: Optional[dict[str, Any]]
) -> dict[str, Any]:
    controls = observed_driver_controls(telemetry)
    if isinstance(setup, dict) and setup.get("action"):
        controls["recommended_adjustment"] = setup.get("line")
        controls["recommended_setup"] = setup
    return controls


def _controls_preserving(telemetry: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    """In-lap pulse must not wipe a completed-lap setup recommendation."""
    controls = observed_driver_controls(telemetry)
    prev = previous.get("driver_controls") if isinstance(previous.get("driver_controls"), dict) else {}
    if prev.get("recommended_adjustment"):
        controls["recommended_adjustment"] = prev.get("recommended_adjustment")
        controls["recommended_setup"] = prev.get("recommended_setup")
    return controls


def player_drs_ahead(telemetry: Optional[dict[str, Any]]) -> Optional[bool]:
    """Player DRS open flag for the car ahead, or None when the snapshot has none.

    The live poll already stores the open flag on ``driver_inputs.drs`` and on
    each row of ``cars_telemetry[].drs`` (1 open, any other number closed). That
    is the flag the battle rule uses as an entry condition. The car-status
    DRS-allowed field is not parsed onto this snapshot, and the F1 26 overtake
    flags are a different system, so neither is substituted. A missing flag is
    None, which the brief treats as DRS not open.
    """
    if not isinstance(telemetry, dict):
        return None

    def _open(value: Any) -> Optional[bool]:
        if value is None or value == "" or isinstance(value, bool):
            return None
        try:
            return int(value) == 1
        except (TypeError, ValueError):
            return None

    inputs = telemetry.get("driver_inputs")
    if isinstance(inputs, dict) and "drs" in inputs:
        return _open(inputs.get("drs"))
    rows = telemetry.get("cars_telemetry")
    if not isinstance(rows, list):
        return None
    try:
        index = int(telemetry.get("player_car_index") or 0)
    except (TypeError, ValueError):
        index = 0
    for row in rows:
        if not isinstance(row, dict) or "drs" not in row:
            continue
        try:
            if int(row.get("index")) != index:
                continue
        except (TypeError, ValueError):
            continue
        return _open(row.get("drs"))
    return None


def radio_from_completed(
    result: ProcessResult,
    gaps: GapContext,
    behind_ms: Optional[float],
    previous: dict[str, Any],
    *,
    session_uid: Any,
    vehicle_idx: Any,
    telemetry: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    state = result.state if isinstance(result.state, dict) else {}
    pace = state.get("pace") if isinstance(state.get("pace"), dict) else {}
    tyres = state.get("tyres") if isinstance(state.get("tyres"), dict) else {}
    fuel = state.get("fuel") if isinstance(state.get("fuel"), dict) else {}
    decision = result.decision if isinstance(result.decision, dict) else {}
    return plan_radio(
        previous,
        lap=result.lap_number,
        live_lap=result.lap_number + 1,
        session_uid=session_uid,
        vehicle_idx=vehicle_idx,
        action=decision.get("action"),
        decision_reason=decision.get("reason"),
        confidence=_num(decision.get("confidence")),
        delta_previous_ms=_num(pace.get("delta_previous_lap_ms")),
        pace_delta_ms=_num(pace.get("pace_delta_from_stint_baseline_ms")),
        wear_delta=_num(tyres.get("wear_delta_avg")),
        tyre_age=_num(tyres.get("tyre_age_at_start")),
        gap_ahead_ms=gaps.avg_delta_to_front_ms,
        gap_behind_ms=behind_ms,
        gap_leader_ms=gaps.avg_delta_to_leader_ms,
        drs_ahead=player_drs_ahead(telemetry),
        repair_reasons=[],
        driver_controls=_controls_with_setup(telemetry, decision.get("setup")),
        pace=pace,
        tyres=tyres,
        fuel=fuel,
        telemetry=telemetry,
        predictions=decision.get("predictions") if isinstance(decision.get("predictions"), dict) else {},
        strategy=result.strategy,
        forecast=result.forecast,
        pitted=bool(state.get("is_pit_lap")),
        position=_position_of(state),
    )


def radio_from_inlap(
    telemetry: dict[str, Any],
    action: Optional[str],
    repairs: list[str],
    previous: dict[str, Any],
) -> dict[str, Any]:
    live_lap = current_live_lap(telemetry) or 0
    rs = telemetry.get("race_state") if isinstance(telemetry.get("race_state"), dict) else {}
    tyres = telemetry.get("tyre_data") if isinstance(telemetry.get("tyre_data"), dict) else {}
    fuel = telemetry.get("fuel") if isinstance(telemetry.get("fuel"), dict) else {}
    return plan_radio(
        previous,
        lap=live_lap,
        live_lap=live_lap,
        session_uid=telemetry.get("session_uid"),
        vehicle_idx=telemetry.get("player_car_index"),
        action=action,
        decision_reason="Observed damage this lap" if repairs else None,
        gap_ahead_ms=_num(rs.get("delta_to_car_in_front")),
        gap_behind_ms=gap_behind_ms(telemetry),
        gap_leader_ms=_num(rs.get("delta_to_leader")),
        drs_ahead=player_drs_ahead(telemetry),
        tyre_age=_num(tyres.get("tyre_age_laps")),
        repair_reasons=repairs,
        driver_controls=_controls_preserving(telemetry, previous),
        tyres=tyres,
        fuel=fuel,
        strategy=previous.get("strategy") if isinstance(previous.get("strategy"), dict) else None,
        forecast=previous.get("forecast") if isinstance(previous.get("forecast"), dict) else None,
        window_tick=False,
        pitted=_in_pit(rs),
        position=_position_of(rs),
        telemetry=telemetry,
    )


def radio_from_track(
    event: TrackEvent, telemetry: dict[str, Any], previous: dict[str, Any]
) -> Optional[dict[str, Any]]:
    """Brief for a safety car / VSC / red flag transition. No strategy call yet."""
    uid = to_pg_session_uid(telemetry.get("session_uid"))
    vid_raw = telemetry.get("player_car_index")
    try:
        vid = int(vid_raw) if vid_raw is not None and vid_raw != "" else None
    except (TypeError, ValueError):
        vid = None
    return plan_track_radio(previous, event, session_uid=uid or None, vehicle_idx=vid)


def react_to_track_events(
    watcher: TrackStatusWatcher,
    telemetry: Optional[dict[str, Any]],
    *,
    emit: bool = True,
    decider: Optional[Callable[[TrackEvent], Optional[dict[str, Any]]]] = None,
    red_decider: Optional[Callable[[TrackEvent], Optional[dict[str, Any]]]] = None,
    on_event: Optional[Callable[[TrackEvent], None]] = None,
) -> list[dict[str, Any]]:
    """Feed one live snapshot to the watcher. Each transition opens the radio at once.

    Runs on every poll, not at the end of a lap, so a safety car is heard in seconds.
    For a safety car or VSC deployment, ``decider`` (``LiveOrchestrator.track_decision``) then
    makes the strategy call and a second message follows the immediate "Stand by".
    A failure here must never stop the lap loop. A missing packet is not a transition:
    the watcher is left as it was.
    """
    if not telemetry or is_telemetry_gap(telemetry):
        return []
    radios: list[dict[str, Any]] = []
    try:
        events = watcher.update(telemetry)
    except Exception:
        logger.exception("track status watcher failed")
        return []
    for event in events:
        logger.info("track status: %s (phase=%s lap=%s)", event.kind, event.phase, event.lap)
        if on_event is not None:
            try:
                on_event(event)
            except Exception:
                logger.exception("track event hook failed for %s", event.kind)
        if event.kind in ("red_flag", "restart"):
            # The green-lap BOX already in the feed is stale. The call published
            # below for this event has not been written yet.
            try:
                drop_stale_queued_messages(drop_actions={"BOX"})
            except Exception:
                logger.exception("could not drop a stale pit call for %s", event.kind)
        try:
            radio = radio_from_track(event, telemetry, read_brief())
        except Exception:
            logger.exception("track status radio failed for %s", event.kind)
            continue
        if radio is None:
            continue
        radios.append(radio)
        if emit:
            publish_radio(radio, kind="track")
        chosen = decider if period_for_event(event.kind) is not None else None
        if event.kind == "red_flag":
            chosen = red_decider
        if chosen is None:
            continue
        try:
            decision = chosen(event)
            if decision is None:
                continue
            logger.info(
                "track decision: %s (%s) %s",
                decision.get("action"),
                event.kind,
                decision.get("reason"),
            )
            call = plan_track_decision(
                read_brief(),
                decision,
                session_uid=radio.get("session_uid"),
                vehicle_idx=radio.get("vehicle_idx"),
            )
        except Exception:
            logger.exception("track decision failed for %s", event.kind)
            continue
        radios.append(call)
        if emit:
            publish_radio(call, kind="track")
    return radios


@dataclass
class InLapPulser:
    """Emit an observed in-lap note at most once per interval_s."""

    interval_s: float = DEFAULT_LIVE_PULSE_S
    fetch: Callable[[], Optional[dict[str, Any]]] = fetch_live_telemetry
    clock: Callable[[], float] = time.monotonic
    last_decision: Optional[dict[str, Any]] = None
    pit_loss_s: Optional[float] = None
    _last_emit_at: Optional[float] = None
    _cues: Any = None
    _damage: Any = field(default=None, repr=False)

    def maybe_emit(self, *, emit: bool = True) -> Optional[ProcessResult]:
        now = self.clock()
        if self._last_emit_at is not None and (now - self._last_emit_at) < self.interval_s:
            return None
        telemetry = self.fetch()
        if not telemetry:
            return None
        try:
            uid = int(telemetry.get("session_uid") or 0)
        except (TypeError, ValueError):
            uid = 0
        if uid == 0:
            return None
        from telemetry.formation_hold import in_formation_hold

        if in_formation_hold(telemetry):
            if emit:
                _publish_race_cue(self, telemetry)
            return None
        live_lap = current_live_lap(telemetry)
        if live_lap is None:
            return None
        self._last_emit_at = now
        cd = telemetry.get("car_damage") if isinstance(telemetry.get("car_damage"), dict) else {}
        session = telemetry.get("session") if isinstance(telemetry.get("session"), dict) else {}
        raw_total = session.get("total_laps")
        try:
            total_laps = int(raw_total) if raw_total not in (None, "") else None
        except (TypeError, ValueError):
            total_laps = None
        repairs = repair_box_reasons(
            cd,
            total_laps=total_laps,
            live_lap=live_lap,
            pit_loss_s=self.pit_loss_s,
        )
        from telemetry.phase5_damage import (
            damage_pulse_state,
            inlap_decision_action,
            worst_damage_pct,
        )

        if self._damage is None:
            self._damage = damage_pulse_state(uid, telemetry.get("player_car_index"))
        brief = read_brief()
        action = inlap_decision_action(brief=brief, last_decision=self.last_decision, repairs=repairs)
        worst = worst_damage_pct(cd)
        air_damage = self._damage.should_air_damage_radio(repairs, worst)
        shown = telemetry
        if self.pit_loss_s is not None and telemetry.get("pit_loss_s") is None:
            shown = dict(telemetry)
            shown["pit_loss_s"] = self.pit_loss_s
        message = format_inlap_race_engineer_message(
            live_lap=live_lap,
            telemetry=shown,
            last_decision=self.last_decision,
            phase5_action=action,
        )
        result = ProcessResult(
            lap_number=live_lap,
            history_max_lap=live_lap,
            state={"lap": live_lap, "live": True},
            decision={"action": action, "source": "in_lap_observed"},
            message=message,
        )
        try:
            result.radio = radio_from_inlap(telemetry, action, repairs, read_brief())
        except Exception:
            logger.exception("in-lap radio score failed")
        if emit:
            if air_damage:
                publish_radio(result.radio, kind="damage", clock=self.clock)
            _publish_race_cue(self, telemetry)
        return result

    def set_damage_ack(self, ack: bool = True) -> None:
        from telemetry.phase5_damage import damage_pulse_state

        if self._damage is None:
            self._damage = damage_pulse_state(None, None)
        self._damage.set_damage_ack(ack)

    def clear_carried_box(self) -> None:
        """A green-lap BOX must not be repeated after a red flag."""
        if (self.last_decision or {}).get("action") == "BOX":
            self.last_decision = None

    def resume_after_interruption(self) -> None:
        """Speak again after a restart. A carried BOX is not repeated."""
        self.clear_carried_box()
        self._last_emit_at = None


def _publish_race_cue(pulser: InLapPulser, telemetry: dict[str, Any]) -> None:
    """One pre-recorded start or final-lap line. Skipped when the MP3 is not on disk."""
    try:
        from telemetry.phase9_radio import RaceCues, load_available

        if pulser._cues is None:
            pulser._cues = RaceCues()
        cue = pulser._cues.consider(telemetry)
        if cue is None:
            return
        available = load_available()
        use_dynamic = cue.clip_id not in available
        if use_dynamic and cue.kind != "formation":
            return
        clips = [] if use_dynamic else [{"message": cue.clip_id}]
        publish_live_message(
            lap_number=cue.lap,
            live_lap=cue.lap,
            text=cue.text,
            session_uid=telemetry.get("session_uid"),
            vehicle_idx=telemetry.get("player_car_index"),
            kind="lap_radio",
            importance=4,
            speak=True,
            lines=[{"who": "engineer", "text": cue.text}],
            clips=clips or None,
            planner="phase9",
            dynamic=use_dynamic,
        )
    except Exception:
        logger.exception("race cue was not published")


@dataclass
class LiveOrchestrator:
    source: Any
    progress: ProgressStore
    bundle: Any = None
    engine_config: EngineConfig = field(default_factory=EngineConfig)
    emit: bool = True
    strategy_prior: Any = None
    damage_cost: Any = None
    pit_loss: Optional[dict[str, Any]] = None
    pit_window: Any = None
    next_stint: Any = None
    fresh_pace: Any = None
    # The other cars on the last live poll (``track_position.Car``), for the rejoin range of a call.
    field_cars: Optional[list[Car]] = None
    field_player: Optional[int] = None
    # Recent lap times (ms) and tyre (compound code, age) of every car, for a red-flag restart.
    field_laps: dict[int, list[float]] = field(default_factory=dict)
    field_tyres: dict[int, tuple[int, int]] = field(default_factory=dict)
    wet_crossover_state: dict[str, Any] = field(default_factory=dict)
    field_session: Any = None
    last_telemetry: Optional[dict[str, Any]] = None
    last_window_call: Optional[str] = None
    last_strategy_state: Optional[dict[str, Any]] = None
    last_sim: Optional[dict[str, Any]] = None
    _announced_new_plan_stint: Optional[int] = field(default=None, repr=False)
    _prev_pit_status: Optional[int] = field(default=None, repr=False)
    _prev_num_pit_stops: Optional[int] = field(default=None, repr=False)
    _announced_new_plan_stop: Optional[int] = field(default=None, repr=False)
    _pending_new_plan_fallback_stop: Optional[int] = field(default=None, repr=False)
    setup_advisor: SetupAdvisor = field(default_factory=SetupAdvisor)
    diag_log: Optional[JsonlLog] = None
    # Set when a tick found a flashback; the caller drops what it kept from the undone laps.
    rewound_to: Optional[int] = None
    # Off unless the live process enables it. Does not change the decision or the radio.
    snapshot_recorder: SnapshotRecorder = field(default_factory=SnapshotRecorder)
    shadow_worker: Optional[ShadowStrategyWorker] = None
    multistop_trace: bool = False
    reconcile_in_lap_stops: bool = False
    # Live UDP poll path only. Replay harness keeps lap-record fallback timing.
    pit_exit_plan_on_poll: bool = False
    grid_position: Optional[int] = None
    opening_sent: bool = False
    # Recovery. These do not change a Phase 5 BOX/STAY_OUT rule.
    gap_polls: int = 0
    _wait_polls: dict[int, int] = field(default_factory=dict)
    _decided: set[tuple[int, int, int]] = field(default_factory=set)
    _skipped: set[tuple[int, int, int]] = field(default_factory=set)
    _regression_lap: Optional[int] = None
    _regression_polls: int = 0
    # Laps strictly before this number are red-flag holes. None until a restart.
    _abandon_before: Optional[int] = None
    _race_phase: str = "green"
    _interrupted_lap: Optional[int] = None
    # Production leaves this as time.monotonic. Replay passes a session clock
    # so the planner pause that follows a lap call uses the same reading.
    clock: Callable[[], float] = field(default=time.monotonic, kw_only=True)

    def update_field(self, telemetry: Optional[dict[str, Any]]) -> None:
        """Keep the gaps, last laps and tyres of every car from one live poll. Never raises."""
        try:
            self.last_telemetry = telemetry
            if not telemetry:
                return
            uid = telemetry.get("session_uid")
            if uid != self.field_session:
                self.field_laps, self.field_tyres, self.field_session = {}, {}, uid
                self.grid_position = None
                self.opening_sent = False
                self._prev_pit_status = None
                self._prev_num_pit_stops = None
                self._announced_new_plan_stop = None
                self._pending_new_plan_fallback_stop = None
                self._announced_new_plan_stint = None
            rows = telemetry.get("cars_progress")
            self.field_cars = cars_from_progress(rows)
            idx = telemetry.get("player_car_index")
            self.field_player = int(idx) if idx is not None and idx != "" else None
            session = telemetry.get("session") if isinstance(telemetry.get("session"), dict) else {}
            try:
                safety = int(session.get("safety_car_status") or -1)
            except (TypeError, ValueError):
                safety = -1
            live_lap = current_live_lap(telemetry)
            if self.grid_position is None and (safety == 3 or (live_lap is not None and live_lap < 1)):
                grid = _position_of(telemetry.get("race_state"))
                if grid:
                    self.grid_position = grid
            for r in rows or []:
                if not isinstance(r, dict):
                    continue
                last = r.get("last_lap_time_ms")
                if isinstance(last, (int, float)) and last > 0 and r.get("index") is not None:
                    laps = self.field_laps.setdefault(int(r["index"]), [])
                    if not laps or laps[-1] != last:
                        laps.append(float(last))
                        del laps[:-12]
            for r in telemetry.get("cars_compounds") or []:
                if isinstance(r, dict) and r.get("index") is not None and r.get("tyre_compound_actual") is not None:
                    self.field_tyres[int(r["index"])] = (
                        int(r["tyre_compound_actual"]),
                        int(r.get("tyres_age_laps") or 0),
                    )
        except Exception:
            logger.exception("field gaps unavailable")
            self.field_cars, self.field_player = None, None

    @property
    def last_processed_lap(self) -> Optional[int]:
        return self.progress.get(self.source.session_uid, self.source.vehicle_idx)

    def _set_last(self, lap: int) -> None:
        self.progress.set(self.source.session_uid, self.source.vehicle_idx, lap)

    def _rewind(self, lap: int) -> None:
        """A flashback took back laps already processed: drop them so they are analysed again."""
        removed = self.source.discard_laps_after(lap)
        self._set_last(lap)
        self._forget_after(lap)
        self.last_window_call = None
        self.setup_advisor.reset()
        if self.emit:
            rewind_brief(lap)
        self.rewound_to = lap
        logger.info(
            "flashback: session=%s back to lap %s completed; %s built laps removed",
            self.source.session_uid,
            lap,
            removed,
        )

    def note_telemetry_gap(self) -> None:
        """A missing packet. Does not rewind, skip a lap, or clear the strategy call."""
        self.gap_polls += 1

    def note_track_event(self, event: TrackEvent) -> None:
        """Race-control input. Does not choose BOX or STAY_OUT.

        A red flag records the interrupted lap. A restart stops the wait for an
        official time on the laps before racing resumes. Other events only
        update the phase so a gap cannot be mistaken for them.
        """
        if event.kind == "red_flag":
            self._race_phase = "red"
            self._interrupted_lap = event.lap
            logger.info(
                "red flag at lap %s; the interrupted lap will not be allowed to stall the restart",
                event.lap,
            )
            return
        if event.kind == "restart":
            self._race_phase = "green"
            boundary = event.lap
            if boundary is None and self._interrupted_lap is not None:
                boundary = int(self._interrupted_lap) + 1
            if boundary is not None:
                self._abandon_before = int(boundary)
                logger.info(
                    "restart at lap %s; stop waiting for an official time before that lap",
                    boundary,
                )
            else:
                logger.info("restart; official-time waits stay bounded")
            return
        if event.kind in ("sc_deployed", "vsc_deployed", "sc_ending"):
            self._race_phase = event.phase

    def _lap_key(self, lap: int) -> tuple[int, int, int]:
        return (int(self.source.session_uid), int(self.source.vehicle_idx), int(lap))

    def _forget_after(self, lap: int) -> None:
        """A confirmed flashback may be analysed again. Later decisions are not kept."""
        uid = int(self.source.session_uid)
        vid = int(self.source.vehicle_idx)
        self._decided = {k for k in self._decided if k[0] != uid or k[1] != vid or k[2] <= lap}
        self._skipped = {k for k in self._skipped if k[0] != uid or k[1] != vid or k[2] <= lap}
        self._wait_polls = {n: c for n, c in self._wait_polls.items() if n <= lap}

    def history_upto(self, snapshots: Sequence[LapSnapshot], lap_number: int) -> list[LapSnapshot]:
        """Hard boundary: never pass lap > N, or another session's laps, into the decision."""
        uid = self.source.session_uid
        vid = self.source.vehicle_idx
        return [
            s
            for s in snapshots
            if s.lap_number <= lap_number and s.session_uid == uid and s.vehicle_idx == vid
        ]

    def process_completed_lap(self, lap_number: int) -> Optional[ProcessResult]:
        from telemetry.lap_stint_reconcile import reconcile_snapshots, tyre_stop_completed

        raw = self.history_upto(self.source.snapshots(), lap_number)
        if self.reconcile_in_lap_stops:
            snaps = reconcile_snapshots(raw, telemetry=self.last_telemetry)
        else:
            snaps = list(raw)
        current = next((s for s in snaps if s.lap_number == lap_number), None)
        if current is None:
            logger.info("lap %s not in snapshots yet; wait", lap_number)
            return None
        if current.lap_time_ms is None:
            logger.info("lap %s has no official time yet; wait", lap_number)
            return None
        if any(s.lap_number > lap_number for s in snaps):
            raise AssertionError("history_upto leaked future laps")

        state = build_race_state(current, snaps)
        features = extract_features(current, snaps)
        sample = MLSample(
            session_uid=current.session_uid,
            vehicle_idx=current.vehicle_idx,
            lap_number=current.lap_number,
            track=current.track,
            compound_at_start=current.compound_at_start,
            features=features,
        )
        pred_error: Optional[str] = None
        if self.bundle is None:
            pred_error = "ML bundle not loaded"
            predictions = Predictions()
        else:
            try:
                payload = predict_bundle(self.bundle, sample, ENGINE_MODEL)
                predictions = Predictions.from_bundle_output(payload)
            except Exception as exc:
                logger.exception("ML prediction failed for lap %s", lap_number)
                pred_error = str(exc) or PRED_UNAVAILABLE
                predictions = Predictions()

        strategy, fc = self.strategy_for(current, snaps)
        prev_lap = next((s for s in snaps if s.lap_number == lap_number - 1), None)
        next_lap = next((s for s in snaps if s.lap_number == lap_number + 1), None)
        new_plan_event = None
        stop_detected = False
        if prev_lap is not None:
            if self.reconcile_in_lap_stops:
                stop_detected = tyre_stop_completed(
                    prev_lap, current, telemetry=self.last_telemetry, next_lap=next_lap
                )
            else:
                stop_detected = is_real_tyre_stop(prev_lap, current)
        if stop_detected:
            from telemetry.pit_exit_plan import player_race_state as _player_rs

            rs = _player_rs(self.last_telemetry or {})
            try:
                stop_count = int(rs.get("num_pit_stops") or 0)
            except (TypeError, ValueError):
                stop_count = None
            already_spoke = (
                stop_count is not None
                and self._announced_new_plan_stop is not None
                and stop_count <= self._announced_new_plan_stop
            )
            fallback_due = (
                stop_count is not None
                and self._pending_new_plan_fallback_stop is not None
                and stop_count == self._pending_new_plan_fallback_stop
            )
            lap_announce = False
            if not already_spoke and fallback_due:
                lap_announce = True
            elif (
                not already_spoke
                and self._pending_new_plan_fallback_stop is None
            ):
                stint = current.stint_id
                if stint is not None and stint != self._announced_new_plan_stint:
                    lap_announce = True
            if lap_announce:
                stint = current.stint_id
                if stint is not None:
                    self._announced_new_plan_stint = int(stint)
                new_plan_event = build_new_plan_event(
                    lap_number=lap_number,
                    compound_at_start=current.compound_at_start,
                    strategy=strategy,
                    sim=self.last_sim,
                )
                if new_plan_event is not None:
                    self._pending_new_plan_fallback_stop = None
        setup_rec = None
        try:
            wing = self.source.wing_by_lap() if hasattr(self.source, "wing_by_lap") else {}
            setup_rec = self.setup_advisor.recommend(
                self.last_telemetry,
                lap=lap_number,
                pit_this_lap=bool(current.pit_this_lap),
                box_this_lap=bool(strategy and strategy.get("box_this_lap")),
                tyre_wear=current.wear_avg_end,
                wing_damage=wing.get(lap_number) if isinstance(wing, dict) else None,
            )
        except Exception:
            logger.exception("setup advisor failed for lap %s", lap_number)
            setup_rec = None
        gaps = self.source.gap_for(lap_number)
        total = self._race_distance()
        decision = decide(
            state=state,
            current=current,
            features=features,
            predictions=predictions,
            gaps=gaps,
            config=self.engine_config,
            strategy=strategy,
            setup=setup_rec,
            forecast=fc,
            total_laps=total,
            history=snaps,
        )
        if "evaluation" in decision:
            raise AssertionError("live path must not attach post-hoc evaluation")
        self._write_diag(current, decision, strategy, predictions, fc, setup_rec)
        try:
            status = capture_decision_snapshot(
                self.snapshot_recorder,
                telemetry=self.last_telemetry,
                session_uid=getattr(self.source, "session_uid", None),
                completed_lap=lap_number,
                player_lap_time_ms=current.lap_time_ms,
                forecast_brief=fc,
                pit_loss=self.pit_loss if isinstance(self.pit_loss, dict) else None,
                decision_action=decision.get("action") if isinstance(decision, dict) else None,
                total_laps=total,
            )
            if self.snapshot_recorder.enabled:
                logger.info("decision snapshot lap %s: %s", lap_number, status)
        except Exception:
            logger.exception("decision snapshot failed for lap %s", lap_number)
        if self.shadow_worker is not None:
            try:
                self.shadow_worker.submit(
                    {
                        "telemetry": self.last_telemetry,
                        "session_uid": getattr(self.source, "session_uid", None),
                        "completed_lap": lap_number,
                        "player_lap_time_ms": current.lap_time_ms,
                        "forecast": fc,
                        "pit_loss": self.pit_loss if isinstance(self.pit_loss, dict) else None,
                        "decision_action": decision.get("action") if isinstance(decision, dict) else None,
                        "total_laps": total,
                    }
                )
            except Exception:
                logger.exception("shadow strategy schedule failed for lap %s", lap_number)
        message = format_race_engineer_message(
            processed_lap=lap_number,
            state=state,
            decision=decision,
            gaps=gaps,
            prediction_error=pred_error,
            strategy=strategy,
            forecast=fc,
        )
        return ProcessResult(
            lap_number=lap_number,
            history_max_lap=max(s.lap_number for s in snaps),
            state=state,
            decision=decision,
            message=message,
            prediction_error=pred_error,
            strategy=strategy,
            forecast=fc,
            new_plan_event=new_plan_event,
        )

    def _race_distance(self) -> Optional[int]:
        """Prefer the live session packet over the stored session row.

        The database value is still the fallback. A stored distance is not
        allowed to outlive a newer packet for the same session.
        """
        stored = self.source.total_laps() if hasattr(self.source, "total_laps") else None
        session = (self.last_telemetry or {}).get("session")
        session = session if isinstance(session, dict) else {}
        try:
            live = int(session.get("total_laps")) if session.get("total_laps") not in (None, "") else None
        except (TypeError, ValueError):
            live = None
        if live is not None and live <= 0:
            live = None
        if live and stored and live != stored:
            logger.warning(
                "session packet total_laps=%s disagrees with stored total_laps=%s; using the packet",
                live,
                stored,
            )
        return live or stored

    def strategy_for(
        self, current: LapSnapshot, snaps: Sequence[LapSnapshot]
    ) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
        """PHASE 5 forecast + simulator at lap L. Failures leave the PHASE 4 path untouched."""
        self.last_strategy_state = None
        self.last_sim = None
        if self.strategy_prior is None:
            return None, None
        try:
            total = self._race_distance()
            fc = brief_forecast(forecast(current, snaps, self.strategy_prior, total_laps=total), total)
            if total is None:
                return {"available": False, "reason": "total laps unknown"}, fc
            wing = self.source.wing_by_lap() if hasattr(self.source, "wing_by_lap") else {}
            wing = {lap: pct for lap, pct in wing.items() if lap <= current.lap_number}
            ctx: Optional[PitContext] = None
            if hasattr(self.source, "pit_context"):
                try:
                    ctx = self.source.pit_context(current.lap_number)
                except Exception:
                    logger.exception("pit context unavailable for lap %s; simulator uses its assumptions",
                                     current.lap_number)
            live_session = (self.last_telemetry or {}).get("session")
            live_session = live_session if isinstance(live_session, dict) else {}
            stored = self.source.session_rule_inputs() if hasattr(self.source, "session_rule_inputs") else {}
            from telemetry.weather_snapshot import snapshot_from_telemetry as weather_snap_from_tel

            weather_snapshot = weather_snap_from_tel(self.last_telemetry)
            sim = simulate(
                current,
                snaps,
                self.strategy_prior,
                total_laps=total,
                damage=damage_for(self.damage_cost, wing.get(current.lap_number, 0.0))
                if self.damage_cost is not None
                else None,
                wing_by_lap=wing,
                pit_loss=self.pit_loss,
                pit_context=ctx,
                window_calibration=self.pit_window,
                next_stint=self.next_stint,
                fresh_pace=self.fresh_pace,
                previous_call=self.last_window_call,
                cars=self.field_cars,
                player_index=self.field_player,
                session_type=live_session.get("session_type") or stored.get("session_type"),
                track_id=live_session.get("track_id") if live_session.get("track_id") not in (None, -1) else stored.get("track_id"),
                weather=live_session.get("weather", getattr(current, "weather", None)),
                weather_snapshot=weather_snapshot,
                field_tyres=self.field_tyres or None,
                field_laps=self.field_laps or None,
                wet_crossover_previous=self.wet_crossover_state or None,
            )
            if isinstance(sim, dict) and isinstance(sim.get("wet_crossover_state"), dict):
                self.wet_crossover_state = dict(sim["wet_crossover_state"])
            brief = brief_strategy(sim)
            self.last_sim = sim if isinstance(sim, dict) else None
            try:
                brief["timeline"] = stint_timeline(
                    snaps,
                    current.lap_number,
                    brief,
                    session_uid=getattr(current, "session_uid", None),
                    total_laps=total,
                )
            except Exception:
                logger.exception("stint timeline failed for lap %s", current.lap_number)
            self.last_strategy_state = sim.get("state") if isinstance(sim, dict) else None
            if brief.get("available") and brief.get("call"):
                self.last_window_call = brief.get("call")
            if self.multistop_trace:
                try:
                    from telemetry.prerace_strategy import trace_live

                    pit_ms = None
                    if isinstance(self.pit_loss, dict):
                        pit_ms = self.pit_loss.get("pit_loss_ms")
                    trace_live(current, snaps, self.strategy_prior, total, pit_ms, brief, self.last_telemetry)
                except Exception:
                    logger.exception("multi-stop trace failed for lap %s", current.lap_number)
            return brief, fc
        except Exception:
            logger.exception("strategy simulation failed for lap %s", current.lap_number)
            return None, None

    def _write_diag(
        self,
        current: LapSnapshot,
        decision: dict[str, Any],
        strategy: Optional[dict[str, Any]],
        predictions: Predictions,
        forecast: Optional[dict[str, Any]],
        setup_rec: Optional[dict[str, Any]],
    ) -> None:
        if self.diag_log is None:
            return
        try:
            record = build_lap_record(
                current=current,
                decision=decision,
                strategy=strategy,
                predictions=predictions,
                strategy_state=self.last_strategy_state,
                forecast=forecast,
                setup_trace=self.setup_advisor.last_trace,
                telemetry=self.last_telemetry,
            )
            if setup_rec is not None and record.get("setup", {}).get("recommendation") is None:
                record["setup"]["recommendation"] = setup_rec
            write_lap(self.diag_log, record)
        except Exception:
            logger.exception("lap diagnostic failed for lap %s", current.lap_number)

    def track_decision(self, event: TrackEvent) -> Optional[dict[str, Any]]:
        """Box / stay out / stand by when a safety car or VSC comes out. None for other events.

        Uses the last completed lap, so if the lap just ended has not been processed yet it is
        caught up first. Never raises: a failure is a "Strategy unavailable." decision.
        """
        period = period_for_event(event.kind)
        if period is None:
            return None
        try:
            if self.strategy_prior is None:
                return track_unavailable(period, "strategy model not loaded")
            if event.lap is None:
                return track_unavailable(period, "live lap unknown")
            if self.last_processed_lap != event.lap - 1:
                self.tick()
            last = self.last_processed_lap
            if last is None or last != event.lap - 1:
                return track_unavailable(
                    period, f"lap data is behind (processed {last}, now on {event.lap})"
                )
            snaps = self.history_upto(self.source.snapshots(), last)
            current = next((s for s in snaps if s.lap_number == last), None)
            if current is None:
                return track_unavailable(period, f"lap {last} not built yet")
            total = self._race_distance()
            wing = self.source.wing_by_lap() if hasattr(self.source, "wing_by_lap") else {}
            wing = {lap: pct for lap, pct in wing.items() if lap <= last}
            ctx: Optional[PitContext] = None
            if hasattr(self.source, "pit_context"):
                try:
                    ctx = self.source.pit_context(last)
                except Exception:
                    logger.exception("pit context unavailable for lap %s", last)
            return decide_under_track_status(
                current,
                snaps,
                self.strategy_prior,
                period=period,
                box_lap=event.lap,
                total_laps=total,
                pit_loss=self.pit_loss,
                damage=damage_for(self.damage_cost, wing.get(last, 0.0))
                if self.damage_cost is not None
                else None,
                wing_by_lap=wing,
                pit_context=ctx,
                next_stint=self.next_stint,
                fresh_pace=self.fresh_pace,
                cars=self.field_cars,
                player_index=self.field_player,
            )
        except Exception:
            logger.exception("track decision failed for %s", event.kind)
            return track_unavailable(period, "strategy failed")

    def red_flag_decision(self, event: TrackEvent) -> Optional[dict[str, Any]]:
        """Tyre to fit and the odds of the position at the restart, when a red flag comes out.

        None for other events. Same lap catch-up as ``track_decision``. Never raises: a failure
        is a "Strategy unavailable." decision.
        """
        if event.kind != "red_flag":
            return None
        try:
            if self.strategy_prior is None:
                return red_unavailable("strategy model not loaded")
            if event.lap is None:
                return red_unavailable("live lap unknown")
            if self.last_processed_lap != event.lap - 1:
                self.tick()
            last = self.last_processed_lap
            if last is None or last != event.lap - 1:
                return red_unavailable(f"lap data is behind (processed {last}, now on {event.lap})")
            snaps = self.history_upto(self.source.snapshots(), last)
            current = next((s for s in snaps if s.lap_number == last), None)
            if current is None:
                return red_unavailable(f"lap {last} not built yet")
            total = self._race_distance()
            ctx: Optional[PitContext] = None
            if hasattr(self.source, "pit_context"):
                try:
                    ctx = self.source.pit_context(last)
                except Exception:
                    logger.exception("pit context unavailable for lap %s", last)
            live_session = (self.last_telemetry or {}).get("session")
            live_session = live_session if isinstance(live_session, dict) else {}
            stored = self.source.session_rule_inputs() if hasattr(self.source, "session_rule_inputs") else {}
            from telemetry.weather_snapshot import snapshot_from_telemetry as weather_snap_from_tel

            weather_snapshot = weather_snap_from_tel(self.last_telemetry)
            return decide_under_red_flag(
                current,
                snaps,
                self.strategy_prior,
                total_laps=total,
                cars=self.field_cars,
                player_index=self.field_player,
                rival_laps=self.field_laps,
                rival_tyres=self.field_tyres,
                pit_context=ctx,
                next_stint=self.next_stint,
                fresh_pace=self.fresh_pace,
                session_type=live_session.get("session_type") or stored.get("session_type"),
                track_id=live_session.get("track_id") if live_session.get("track_id") not in (None, -1) else stored.get("track_id"),
                weather=live_session.get("weather", getattr(current, "weather", None)),
                weather_snapshot=weather_snapshot,
            )
        except Exception:
            logger.exception("red flag decision failed")
            return red_unavailable("strategy failed")

    def _opening_lap(self, result: ProcessResult) -> None:
        """One line after the first racing lap, only when the grid position was actually seen."""
        from telemetry.battle_radio import opening_lap_line

        line = opening_lap_line(self.grid_position, _position_of(result.state))
        if not line or not self.emit:
            return
        try:
            publish_live_message(
                lap_number=1,
                live_lap=2,
                text=line,
                action="START",
                session_uid=getattr(self.source, "session_uid", None),
                vehicle_idx=getattr(self.source, "vehicle_idx", None),
                kind="lap_radio",
                importance=4,
                speak=True,
                dynamic=True,
                lines=[{"who": "engineer", "text": line}],
                source="automatic",
            )
        except Exception:
            logger.exception("opening-lap radio was not published")

    def maybe_publish_pit_exit_plan(self, telemetry: Optional[dict[str, Any]], *, allow_speak: bool = True) -> None:
        """Speak the post-stop strategy line at pit exit, not at the next completed lap."""
        if not self.emit or not telemetry:
            return
        rs = telemetry.get("race_state")
        rs = rs if isinstance(rs, dict) else {}
        try:
            pit_status = int(rs.get("pit_status") or 0)
        except (TypeError, ValueError):
            pit_status = 0
        try:
            num_stops = int(rs.get("num_pit_stops") or 0)
        except (TypeError, ValueError):
            num_stops = 0
        if not self.pit_exit_plan_on_poll:
            self._prev_pit_status = pit_status
            self._prev_num_pit_stops = num_stops
            return
        from telemetry.pit_exit_plan import (
            compound_known_at_exit,
            pit_exit_edge,
            player_compound_code,
            player_race_state,
        )
        from telemetry.new_plan_radio_publish import maybe_publish_new_plan_radio
        from telemetry.race_brief import read_brief
        from telemetry.strategy_sim import brief_strategy, build_new_plan_event

        prev_status = self._prev_pit_status
        prev_stops = self._prev_num_pit_stops
        exited = pit_exit_edge(
            prev_pit_status=prev_status,
            prev_num_pit_stops=prev_stops,
            pit_status=pit_status,
            num_pit_stops=num_stops,
        )
        self._prev_pit_status = pit_status
        self._prev_num_pit_stops = num_stops
        if not exited:
            return
        if num_stops <= 0:
            return
        if self._announced_new_plan_stop is not None and num_stops <= self._announced_new_plan_stop:
            return
        live_lap = current_live_lap(telemetry)
        if live_lap is None:
            self._pending_new_plan_fallback_stop = num_stops
            return
        vid = getattr(self.source, "vehicle_idx", None)
        compound = player_compound_code(telemetry, vehicle_idx=vid)
        if not compound_known_at_exit(compound):
            self._pending_new_plan_fallback_stop = num_stops
            return
        brief = brief_strategy(self.last_sim) if isinstance(self.last_sim, dict) else None
        if not brief or not brief.get("available"):
            persisted = read_brief(session_uid=getattr(self.source, "session_uid", None))
            strat = persisted.get("strategy") if isinstance(persisted, dict) else None
            brief = strat if isinstance(strat, dict) and strat.get("available") else None
        event = build_new_plan_event(
            lap_number=int(live_lap),
            compound_at_start=compound,
            strategy=brief,
            sim=self.last_sim if isinstance(self.last_sim, dict) else None,
        )
        if event is None:
            self._pending_new_plan_fallback_stop = num_stops
            return
        maybe_publish_new_plan_radio(
            lap=int(live_lap),
            event=event,
            v1_radio=None,
            session_uid=getattr(self.source, "session_uid", None),
            publish=publish_radio,
            clock=self.clock,
            allow_speak=allow_speak,
        )
        self._announced_new_plan_stop = num_stops
        self._pending_new_plan_fallback_stop = None

    def _confirm_regression(self, observed: int) -> bool:
        """True when a lower completed-lap reading has repeated often enough to be a flashback."""
        if observed == self._regression_lap:
            self._regression_polls += 1
        else:
            self._regression_lap = observed
            self._regression_polls = 1
        if self._regression_polls < FLASHBACK_CONFIRM_POLLS:
            logger.info(
                "completed lap read %s is behind processed %s (%s/%s); holding, not a flashback yet",
                observed,
                self.last_processed_lap,
                self._regression_polls,
                FLASHBACK_CONFIRM_POLLS,
            )
            return False
        self._regression_lap = None
        self._regression_polls = 0
        return True

    def _skip_without_decision(self, lap: int, newest: int, reason: str) -> None:
        """Move past a lap that will not be decided. No BOX/STAY_OUT call is made."""
        key = self._lap_key(lap)
        self._skipped.add(key)
        self._wait_polls.pop(lap, None)
        abandoned = self._abandon_before is not None and lap < self._abandon_before
        # A hole behind a later lap is expected after a red flag. The timeout
        # and the restart are the cases that would otherwise stall the engineer.
        log = logger.warning if abandoned or lap >= newest else logger.info
        log(
            "lap %s session=%s skipped without a decision (%s)",
            lap,
            self.source.session_uid,
            reason,
        )
        # A hole behind a later completed lap does not move the mark on its own:
        # the later timed lap does. A restart, or the newest lap after the wait
        # budget, must move it or the engineer stalls on the hole.
        if abandoned or lap >= newest:
            self._set_last(lap)

    def tick(self) -> list[ProcessResult]:
        """Process newly completed laps in order. Does not advance on failure.

        An untimed lap behind a later completed lap is skipped. A red flag leaves
        the interrupted lap without an official time, and the restart can omit a
        lap number. That hole is not waited on forever: the newest lap waits at
        most ``LAP_RECORD_WAIT_POLLS`` polls, and a restart abandons the wait for
        laps before racing resumes. A missing completed-lap read is not a flashback
        until the same lower reading repeats. A skipped lap is not decided.
        """
        try:
            newest = self.source.newest_completed_lap()
        except Exception:
            logger.exception(
                "completed-lap read failed session=%s; holding at lap %s (telemetry gap, not a flashback)",
                getattr(self.source, "session_uid", None),
                self.last_processed_lap,
            )
            self.note_telemetry_gap()
            return []
        last = self.last_processed_lap
        if newest is None and last is None:
            return []
        observed = 0 if newest is None else int(newest)
        if last is not None and observed < last:
            if not self._confirm_regression(observed):
                return []
            self._rewind(observed)
            last = self.last_processed_lap
            if newest is None:
                return []
        else:
            self._regression_lap = None
            self._regression_polls = 0
        if newest is None:
            return []
        start = 1 if last is None else last + 1
        phase = lifecycle_phase_from_telemetry(self.last_telemetry)
        if phase == "idle":
            self._set_last(newest)
            return []
        catch_up_speech = newest > start
        emitted: list[ProcessResult] = []
        for lap in range(start, newest + 1):
            key = self._lap_key(lap)
            if key in self._decided:
                logger.info(
                    "lap %s already decided for session %s; not repeating",
                    lap,
                    self.source.session_uid,
                )
                self._set_last(lap)
                continue
            if key in self._skipped:
                abandoned = self._abandon_before is not None and lap < self._abandon_before
                if abandoned or lap >= newest:
                    self._set_last(lap)
                continue
            try:
                self.source.refresh_tables()
                has_time = True
                if hasattr(self.source, "lap_has_time"):
                    has_time = bool(self.source.lap_has_time(lap))
                result: Optional[ProcessResult] = None
                if has_time:
                    result = self.process_completed_lap(lap)
                if result is None:
                    waited = self._wait_polls.get(lap, 0) + 1
                    self._wait_polls[lap] = waited
                    disposition = lap_record_disposition(
                        lap=lap,
                        newest=newest,
                        waited_polls=waited,
                        has_record=False,
                        abandon_before=self._abandon_before,
                    )
                    if disposition == "wait":
                        logger.info(
                            "lap %s not timed yet; wait (%s/%s)",
                            lap,
                            waited,
                            LAP_RECORD_WAIT_POLLS,
                        )
                        break
                    if lap < newest and self._abandon_before is None:
                        reason = f"no official time while lap {newest} is already complete"
                    elif self._abandon_before is not None and lap < self._abandon_before:
                        reason = f"red-flag restart resumed at lap {self._abandon_before}"
                    else:
                        reason = f"no official time after {waited} polls"
                    self._skip_without_decision(lap, newest, reason)
                    continue
                self._wait_polls.pop(lap, None)
                self._decided.add(key)
                self._set_last(lap)
                emitted.append(result)
                if self.emit:
                    logger.info(
                        "processed session=%s lap=%s action=%s",
                        self.source.session_uid,
                        lap,
                        result.decision.get("action"),
                    )
                    try:
                        tel = fetch_live_telemetry()
                        if tel:
                            self.last_telemetry = tel
                            lap_phase = lifecycle_phase_from_telemetry(tel)
                            if lap_phase is not None:
                                phase = lap_phase
                        brief_in = read_brief(session_uid=self.source.session_uid)
                        result.radio = radio_from_completed(
                            result,
                            self.source.gap_for(lap),
                            gap_behind_ms(tel),
                            brief_in,
                            session_uid=self.source.session_uid,
                            vehicle_idx=self.source.vehicle_idx,
                            telemetry=tel,
                        )
                    except Exception:
                        logger.exception("radio score failed for lap %s", lap)
                    live_startup = phase in ("live_confirmed", "live_unconfirmed")
                    allow_speak = phase in (
                        None,
                        "live_confirmed",
                        "live_unconfirmed",
                    ) and (not live_startup or not catch_up_speech or lap == newest)
                    lap_feed_mute = bool(
                        result.new_plan_event
                        and isinstance(result.radio, dict)
                        and str(result.radio.get("radio_code") or "").startswith("pit_window:")
                    )
                    mute_identical_pit = bool(
                        isinstance(result.radio, dict) and result.radio.get("mute_identical_pit_window_feed")
                    )
                    mute_stay_out_pit = suppress_false_stay_out_in_pit_lane(tel, result)
                    if mute_stay_out_pit:
                        logger.info(
                            "lap %s: in pit lane at line crossing; suppressing false STAY_OUT speech",
                            lap,
                        )
                    publish_radio(
                        result.radio,
                        kind="lap_radio",
                        clock=self.clock,
                        allow_speak=allow_speak and not mute_stay_out_pit,
                        suppress_feed=lap_feed_mute or mute_identical_pit or mute_stay_out_pit,
                    )
                    if result.new_plan_event:
                        from telemetry.new_plan_radio_publish import maybe_publish_new_plan_radio

                        maybe_publish_new_plan_radio(
                            lap=lap,
                            event=result.new_plan_event,
                            v1_radio=result.radio,
                            session_uid=self.source.session_uid,
                            publish=publish_radio,
                            clock=self.clock,
                            allow_speak=allow_speak,
                        )
                    if lap == 1 and not self.opening_sent:
                        self.opening_sent = True
                        self._opening_lap(result)
            except Exception:
                logger.exception(
                    "processing failed session=%s lap=%s; last_processed stays %s",
                    self.source.session_uid,
                    lap,
                    self.last_processed_lap,
                )
                break
        return emitted


def load_bundle_excluding(session_uid: int) -> Any:
    """Fit PHASE 4 models on every other session. Live session is never in train."""
    snaps = snapshots_from_db()
    train = [s for s in snaps if s.session_uid != session_uid]
    samples = build_samples(train)
    valid = filter_valid(samples, "next_lap_time_ms")
    if len(valid) < 8:
        logger.warning("not enough historical samples (%s); predictions unavailable", len(valid))
        return None
    logger.info("fitting ML bundle on %s samples from other sessions", len(valid))
    return fit_bundle(samples)


def load_strategy_excluding(session_uid: int) -> tuple[Any, Any]:
    """PHASE 5 prior + wing damage cost from every other session. Live session is never in train."""
    train = [s for s in snapshots_from_db() if s.session_uid != session_uid]
    if not train:
        logger.warning("no historical races; strategy unavailable")
        return None, None
    prior = fit_prior(train)
    wing = {k: v for k, v in load_lap_wing_damage().items() if k[0] != session_uid}
    cost = fit_damage_cost(train, wing)
    logger.info(
        "strategy prior on %s races; wing cost %.1f ms/%% (%s)",
        len(prior.train_session_uids),
        cost.effective_ms_per_pct(),
        "fitted" if cost.significant else "assumed",
    )
    return prior, cost


def run_loop(
    *,
    session_uid: Optional[int],
    vehicle_idx: Optional[int],
    poll_interval: float,
    from_lap: Optional[int],
    once: bool,
    progress: ProgressStore,
    source_factory=None,
    live_pulse_s: float = DEFAULT_LIVE_PULSE_S,
    telemetry_url: str = DEFAULT_TELEMETRY_URL,
    diagnose: Optional[bool] = None,
    max_polls: Optional[int] = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    set_race_start_rule(LIVE_RACE_START_RULE)
    logger.info("race-start laps in pace fits: %s", LIVE_RACE_START_RULE)
    diag_on = diagnostics_enabled() if diagnose is None else bool(diagnose)
    diag_log = JsonlLog(default_log_root()) if diag_on else None
    if diag_log is not None:
        logger.info("live diagnostics -> %s", diag_log.root)
    bundle_uid: Optional[int] = None
    bundle = None
    prior: Any = None
    cost: Any = None
    pit = None
    ns = None
    fp = None
    window_cal = None
    orch: Optional[LiveOrchestrator] = None
    idle_logged = False
    n_polls = 0
    pulser = InLapPulser(
        interval_s=max(1.0, float(live_pulse_s)),
        fetch=lambda: fetch_live_telemetry(telemetry_url),
        clock=clock,
    )
    shadow_worker = ShadowStrategyWorker(diag_log.root if diag_log is not None else default_log_root())

    watcher = TrackStatusWatcher()
    # Last phase read from the API payload. This process does not record sessions.
    seen_phase: Optional[str] = None

    def resolve_target(tel: Optional[dict[str, Any]]) -> tuple[Optional[int], int]:
        return resolve_watch_target(
            cli_session_uid=session_uid,
            cli_vehicle_idx=vehicle_idx,
            telemetry=tel,
            db_session_uid=None,
        )

    while True:
        n_polls += 1
        live = fetch_live_telemetry(telemetry_url)
        phase = lifecycle_phase_from_telemetry(live)
        if phase is not None and phase != seen_phase:
            logger.info("session lifecycle from telemetry: %s", phase)
            seen_phase = phase
        # A missing packet is not a session change. Keep the race we already
        # have and still drain completed laps from the database. The API
        # process owns session lifecycle; this loop owns recovery.
        if is_telemetry_gap(live) and orch is not None:
            logger.info(
                "telemetry gap; holding session_uid=%s vehicle_idx=%s",
                orch.source.session_uid,
                orch.source.vehicle_idx,
            )
            orch.note_telemetry_gap()
            try:
                completed = orch.tick()
            except Exception:
                logger.exception("lap processing failed during a telemetry gap")
                completed = []
            if orch.rewound_to is not None:
                pulser.last_decision = None
                orch.rewound_to = None
            if completed:
                pulser.last_decision = completed[-1].decision
            if once or (max_polls is not None and n_polls >= max_polls):
                return 0
            sleep(poll_interval)
            continue
        uid, vid = resolve_target(live)
        if uid is None:
            if not idle_logged:
                logger.info("no live session yet; wait")
                idle_logged = True
            pulser.maybe_emit(emit=True)
            if once or (max_polls is not None and n_polls >= max_polls):
                return 0
            n_polls += 1
            sleep(poll_interval)
            continue
        idle_logged = False
        replaced = False
        if (
            orch is None
            or orch.source.session_uid != uid
            or orch.source.vehicle_idx != vid
        ):
            replaced = orch is not None
            if orch is not None:
                try:
                    orch.snapshot_recorder.drop_queued()
                except Exception:
                    logger.exception("could not drop queued snapshots for the previous session")
                try:
                    drop_stale_queued_messages(other_than=uid)
                except Exception:
                    logger.exception("could not drop queued radio for the previous session")
            src = (source_factory(uid, vid) if source_factory else DbLapSource(uid, vid))
            if replaced:
                try:
                    from telemetry.radio_talk_controls import sync_talk_controls_for_session

                    sync_talk_controls_for_session(read_brief(), session_uid=uid, write=True)
                except Exception:
                    logger.exception("could not clear talk-control stamps for new session")
            orch = LiveOrchestrator(
                source=src, progress=progress, bundle=bundle, strategy_prior=prior, damage_cost=cost,
                multistop_trace=True,
                clock=clock,
                reconcile_in_lap_stops=True,
                pit_exit_plan_on_poll=True,
            )
            from telemetry.lap_builder import connect as pg_connect

            orch.snapshot_recorder = SnapshotRecorder(connect=pg_connect, enabled=True)
            orch.shadow_worker = shadow_worker
            if from_lap is not None and orch.last_processed_lap is None:
                orch.progress.set(uid, vid, from_lap)
                logger.info("from-lap: last_processed_lap=%s", from_lap)
            logger.info("watching session_uid=%s vehicle_idx=%s last_processed=%s",
                        uid, vid, orch.last_processed_lap)
        orch.diag_log = diag_log
        loaded_now = False
        if bundle_uid != uid:
            try:
                bundle = load_bundle_excluding(uid)
            except Exception:
                logger.exception("ML fit failed; continuing with predictions unavailable")
                bundle = None
            try:
                prior, cost = load_strategy_excluding(uid)
            except Exception:
                logger.exception("strategy fit failed; continuing with PHASE 4 box logic")
                prior, cost = None, None
            if prior is not None and hasattr(prior, "train_session_uids"):
                try:
                    from telemetry.strategy_prior_live import live_track_key_from_telemetry, publish_live_db_prior

                    track = live_track_key_from_telemetry(live)
                    if track is not None:
                        publish_live_db_prior(uid, prior, track=track)
                    else:
                        logger.warning("live prior not published: track unknown for session %s", uid)
                except Exception:
                    logger.exception("live prior publish failed (in-memory prior kept) for session %s", uid)
            try:
                pit = session_pit_loss(uid)
            except Exception:
                logger.exception("pit-loss lookup failed; simulator keeps the fixed default")
                pit = None
            if pit is not None:
                logger.info(
                    "pit loss %.1f s (%s, %s, %s stops)",
                    pit["pit_loss_ms"] / 1000.0, pit["source"], pit["reliability"], pit["n_stops"],
                )
            try:
                ns = load_next_stint_excluding(uid)
            except Exception:
                logger.exception("next-stint model fit failed; simulator keeps phase5_v2")
                ns = None
            logger.info("next-stint degradation: %s", "phase5_v2" if ns is None else f"{ns.version} ({ns.n_stints} stints)")
            try:
                fp = load_fresh_pace_excluding(uid)
            except Exception:
                logger.exception("fresh-pace model fit failed; simulator keeps the phase5_v2 compound step")
                fp = None
            logger.info(
                "fresh-tyre pace: %s",
                "phase5_v2 (300 ms/step)" if fp is None
                else f"{fp.version} ({'learned step' if fp.use_learned else 'current-stint reference, assumed 300 ms/step'})",
            )
            engineer_model = engineer_model_name(ns, fp)
            try:
                window_cal = load_pit_window(engineer_model)
            except Exception:
                logger.exception("pit-window calibration unreadable; box when cheapest (uncalibrated)")
                window_cal = None
            logger.info(
                "pit window: %s",
                "uncalibrated (box when cheapest)"
                if window_cal is None or window_cal.box_threshold_ms is None
                else f"{window_cal.version}, box threshold {window_cal.box_threshold_ms / 1000.0:.2f} s",
            )
            bundle_uid = uid
            loaded_now = True
        # The models are loaded once per session. A later car-index change builds a
        # new orchestrator that only receives the prior through its constructor, so
        # the calibration and the measured pit loss have to be applied again.
        if replaced and not loaded_now:
            logger.info(
                "session %s car %s: reapplying pit window %s and pit loss %s",
                uid,
                vid,
                "uncalibrated"
                if window_cal is None or getattr(window_cal, "box_threshold_ms", None) is None
                else f"{getattr(window_cal, 'version', None)} "
                f"{window_cal.box_threshold_ms / 1000.0:.2f}s",
                "fixed default" if not isinstance(pit, dict) else pit.get("source"),
            )
        orch.bundle = bundle
        orch.strategy_prior = prior
        orch.damage_cost = cost
        orch.pit_loss = pit
        orch.pit_window = window_cal
        orch.next_stint = ns
        orch.fresh_pace = fp
        # Safety car / VSC / red flag: every poll, ahead of the lap work so it is heard in seconds.
        pit_now = orch.pit_loss if isinstance(orch.pit_loss, dict) else None
        if pit_now and pit_now.get("pit_loss_ms") is not None:
            pulser.pit_loss_s = float(pit_now["pit_loss_ms"]) / 1000.0
        if replaced:
            pulser.last_decision = None
            pulser._last_emit_at = None
        orch.update_field(live)
        phase_allow = phase in (None, "live_confirmed", "live_unconfirmed")
        orch.maybe_publish_pit_exit_plan(live, allow_speak=phase_allow)

        def _on_track(event: TrackEvent) -> None:
            orch.note_track_event(event)
            if event.kind == "red_flag":
                pulser.clear_carried_box()
            elif event.kind == "restart":
                pulser.resume_after_interruption()

        react_to_track_events(
            watcher,
            live,
            decider=orch.track_decision,
            red_decider=orch.red_flag_decision,
            on_event=_on_track,
        )
        completed = orch.tick()
        if orch.rewound_to is not None:
            pulser.last_decision = None
            orch.rewound_to = None
        if completed:
            pulser.last_decision = completed[-1].decision
        pulser.maybe_emit(emit=True)
        if once or (max_polls is not None and n_polls >= max_polls):
            return 0
        sleep(poll_interval)


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="PHASE 4.1 live lap Race Engineer (polls DB, not UDP ticks).")
    p.add_argument("--session-uid", type=int, default=None, help="Signed session_uid. Default: live /telemetry, else latest race_state by created_at.")
    p.add_argument("--vehicle-idx", type=int, default=None, help="Player car. Default: live player_car_index, else 21.")
    p.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_S, help="Seconds between completion checks.")
    p.add_argument("--live-pulse", type=float, default=DEFAULT_LIVE_PULSE_S, help="Seconds between in-lap live updates.")
    p.add_argument("--telemetry-url", type=str, default=DEFAULT_TELEMETRY_URL, help="FastAPI live telemetry URL.")
    p.add_argument("--from-lap", type=int, default=None, help="Treat this lap as already processed (no catch-up).")
    p.add_argument("--once", action="store_true", help="Drain currently completed laps and exit.")
    p.add_argument("--state-file", type=str, default=None, help="JSON progress path (default models/phase4/live_progress.json).")
    p.add_argument(
        "--diagnose",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Write logs/live_validation JSONL. Default on unless F1_LIVE_DIAG=0.",
    )
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def _userdb_finalize_live_on_exit() -> None:
    try:
        from telemetry.session_lifecycle import get_lifecycle
        from telemetry.userdb.hooks import notify_session_ended

        live = get_lifecycle().view().get("live") or {}
        uid = live.get("session_uid")
        if uid in (None, ""):
            return
        notify_session_ended(uid, reason="graceful_shutdown")
    except Exception:
        logger.debug("userdb engineer exit hook skipped", exc_info=True)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    try:
        from telemetry.userdb import create_userdb_recorder_from_env

        userdb = create_userdb_recorder_from_env()
        if userdb is not None:
            logger.info("User DB recorder hooks active in live engineer process")
            import atexit

            atexit.register(_userdb_finalize_live_on_exit)
    except Exception:
        logger.exception("User DB hook startup failed")
    path = Path(args.state_file) if args.state_file else default_progress_path()
    progress = JsonFileProgress(path)
    logger.info("progress file %s", path)
    try:
        clear_live_messages()
        clear_brief()
        logger.info("cleared live message feed and race brief")
    except Exception:
        logger.exception("could not clear live message feed")
    # Load the recorded radio now, not on the first call: it checks about a thousand clips.
    import threading

    from telemetry.radio_clips import shared as recorded_radio

    threading.Thread(target=recorded_radio().status, name="radio-clips", daemon=True).start()
    return run_loop(
        session_uid=args.session_uid,
        vehicle_idx=args.vehicle_idx,
        poll_interval=max(0.2, float(args.poll_interval)),
        from_lap=args.from_lap,
        once=bool(args.once),
        progress=progress,
        live_pulse_s=max(1.0, float(args.live_pulse)),
        telemetry_url=str(args.telemetry_url),
        diagnose=args.diagnose,
    )


if __name__ == "__main__":
    sys.exit(main())
