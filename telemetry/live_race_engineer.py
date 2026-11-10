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

UDP ingestion stays in the FastAPI process. Completed-lap analysis polls
Postgres. In-lap analysis polls GET /telemetry.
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
from telemetry.race_engineer_message import (
    PRED_UNAVAILABLE,
    format_inlap_race_engineer_message,
    format_race_engineer_message,
    observed_repair_reasons,
)
from telemetry.race_state import (
    LapSnapshot,
    build_race_state,
    snapshots_from_db,
)

logger = logging.getLogger("telemetry.live_race_engineer")

# Same player car as the validated historical pipeline.
DEFAULT_VEHICLE_IDX = 21
DEFAULT_POLL_S = 1.0
DEFAULT_LIVE_PULSE_S = 20.0
DEFAULT_TELEMETRY_URL = "http://127.0.0.1:8000/telemetry"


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


class DbLapSource:
    """Live/historical Postgres. Rebuilds ``lap`` / ``lap_feature`` via existing builders."""

    def __init__(self, session_uid: int, vehicle_idx: int = DEFAULT_VEHICLE_IDX) -> None:
        self.session_uid = int(session_uid)
        self.vehicle_idx = int(vehicle_idx)
        self._gaps: dict[tuple[int, int, int], GapContext] = {}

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


class MemoryLapSource:
    """Harness: feed completed laps in order without starting the game."""

    def __init__(
        self,
        snapshots: Sequence[LapSnapshot],
        *,
        session_uid: int,
        vehicle_idx: int = DEFAULT_VEHICLE_IDX,
        gaps: Optional[dict[int, GapContext]] = None,
    ) -> None:
        self.session_uid = session_uid
        self.vehicle_idx = vehicle_idx
        self._all = list(snapshots)
        self.completed: list[int] = []
        self.gaps = gaps or {}
        self.refresh_calls = 0
        self.fail_refresh = False

    def complete(self, lap_number: int) -> None:
        if lap_number not in self.completed:
            self.completed.append(int(lap_number))

    def newest_completed_lap(self) -> Optional[int]:
        return max(self.completed) if self.completed else None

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


def fetch_live_telemetry(url: str = DEFAULT_TELEMETRY_URL) -> Optional[dict[str, Any]]:
    """Live UDP snapshot from FastAPI. Not a DB read and not an UDP-tick ML call."""
    try:
        with urllib.request.urlopen(url, timeout=2.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None
    return payload if isinstance(payload, dict) else None


def current_live_lap(telemetry: dict[str, Any]) -> Optional[int]:
    lap = telemetry.get("lap") if isinstance(telemetry.get("lap"), dict) else {}
    rs = telemetry.get("race_state") if isinstance(telemetry.get("race_state"), dict) else {}
    for v in (lap.get("current_lap_num"), rs.get("lap_number")):
        if v is None or v == "":
            continue
        try:
            n = int(v)
        except (TypeError, ValueError):
            continue
        if n >= 1:
            return n
    return None


@dataclass
class InLapPulser:
    """Emit an observed in-lap note at most once per interval_s."""

    interval_s: float = DEFAULT_LIVE_PULSE_S
    fetch: Callable[[], Optional[dict[str, Any]]] = fetch_live_telemetry
    clock: Callable[[], float] = time.monotonic
    last_decision: Optional[dict[str, Any]] = None
    _last_emit_at: Optional[float] = None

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
        live_lap = current_live_lap(telemetry)
        if live_lap is None:
            return None
        self._last_emit_at = now
        cd = telemetry.get("car_damage") if isinstance(telemetry.get("car_damage"), dict) else {}
        repairs = observed_repair_reasons(cd)
        if repairs:
            action = "BOX"
        else:
            raw = (self.last_decision or {}).get("action")
            action = str(raw) if raw else None
        message = format_inlap_race_engineer_message(
            live_lap=live_lap,
            telemetry=telemetry,
            last_decision=self.last_decision,
        )
        result = ProcessResult(
            lap_number=live_lap,
            history_max_lap=live_lap,
            state={"lap": live_lap, "live": True},
            decision={"action": action, "source": "in_lap_observed"},
            message=message,
        )
        if emit:
            print(result.message, flush=True)
            logger.info("in-lap pulse lap=%s action=%s", live_lap, action)
            try:
                publish_live_message(
                    lap_number=live_lap,
                    live_lap=live_lap,
                    text=result.message,
                    action=action,
                    session_uid=uid,
                    vehicle_idx=telemetry.get("player_car_index"),
                    kind="in_lap",
                    replace_kind=True,
                )
            except Exception:
                logger.exception("could not write in-lap message feed for UI")
        return result


@dataclass
class LiveOrchestrator:
    source: Any
    progress: ProgressStore
    bundle: Any = None
    engine_config: EngineConfig = field(default_factory=EngineConfig)
    emit: bool = True

    @property
    def last_processed_lap(self) -> Optional[int]:
        return self.progress.get(self.source.session_uid, self.source.vehicle_idx)

    def _set_last(self, lap: int) -> None:
        self.progress.set(self.source.session_uid, self.source.vehicle_idx, lap)

    def history_upto(self, snapshots: Sequence[LapSnapshot], lap_number: int) -> list[LapSnapshot]:
        """Hard boundary: never pass lap > N into Race State / ML / Decision."""
        return [s for s in snapshots if s.lap_number <= lap_number]

    def process_completed_lap(self, lap_number: int) -> Optional[ProcessResult]:
        snaps = self.history_upto(self.source.snapshots(), lap_number)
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

        gaps = self.source.gap_for(lap_number)
        decision = decide(
            state=state,
            current=current,
            features=features,
            predictions=predictions,
            gaps=gaps,
            config=self.engine_config,
        )
        if "evaluation" in decision:
            raise AssertionError("live path must not attach post-hoc evaluation")
        message = format_race_engineer_message(
            processed_lap=lap_number,
            state=state,
            decision=decision,
            gaps=gaps,
            prediction_error=pred_error,
        )
        return ProcessResult(
            lap_number=lap_number,
            history_max_lap=max(s.lap_number for s in snaps),
            state=state,
            decision=decision,
            message=message,
            prediction_error=pred_error,
        )

    def tick(self) -> list[ProcessResult]:
        """Process newly completed laps in order. Does not advance on failure."""
        newest = self.source.newest_completed_lap()
        if newest is None:
            return []
        last = self.last_processed_lap
        start = 1 if last is None else last + 1
        emitted: list[ProcessResult] = []
        for lap in range(start, newest + 1):
            try:
                self.source.refresh_tables()
                has_time = True
                if hasattr(self.source, "lap_has_time"):
                    has_time = bool(self.source.lap_has_time(lap))
                if not has_time:
                    if last is None and lap < newest:
                        logger.info(
                            "lap %s untimed while newest completed is %s; skip",
                            lap,
                            newest,
                        )
                        continue
                    logger.info("lap %s not timed in lap table yet; wait", lap)
                    break
                result = self.process_completed_lap(lap)
                if result is None:
                    break
                self._set_last(lap)
                emitted.append(result)
                if self.emit:
                    print(result.message, flush=True)
                    logger.info("processed session=%s lap=%s action=%s",
                                self.source.session_uid, lap, result.decision.get("action"))
                    try:
                        conf = result.decision.get("confidence")
                        publish_live_message(
                            lap_number=lap,
                            text=result.message,
                            action=result.decision.get("action"),
                            confidence=float(conf) if isinstance(conf, (int, float)) else None,
                            session_uid=self.source.session_uid,
                            vehicle_idx=self.source.vehicle_idx,
                            kind="lap_complete",
                        )
                    except Exception:
                        logger.exception("could not write live message feed for UI")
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
) -> int:
    bundle_uid: Optional[int] = None
    bundle = None
    orch: Optional[LiveOrchestrator] = None
    idle_logged = False
    pulser = InLapPulser(
        interval_s=max(1.0, float(live_pulse_s)),
        fetch=lambda: fetch_live_telemetry(telemetry_url),
    )

    def resolve_target() -> tuple[Optional[int], int]:
        tel = fetch_live_telemetry(telemetry_url)
        return resolve_watch_target(
            cli_session_uid=session_uid,
            cli_vehicle_idx=vehicle_idx,
            telemetry=tel,
            db_session_uid=None,
        )

    while True:
        uid, vid = resolve_target()
        if uid is None:
            if not idle_logged:
                logger.info("no live session yet; wait")
                idle_logged = True
            pulser.maybe_emit(emit=True)
            if once:
                return 0
            time.sleep(poll_interval)
            continue
        idle_logged = False
        if (
            orch is None
            or orch.source.session_uid != uid
            or orch.source.vehicle_idx != vid
        ):
            src = (source_factory(uid, vid) if source_factory else DbLapSource(uid, vid))
            orch = LiveOrchestrator(source=src, progress=progress, bundle=bundle)
            if from_lap is not None and orch.last_processed_lap is None:
                orch.progress.set(uid, vid, from_lap)
                logger.info("from-lap: last_processed_lap=%s", from_lap)
            logger.info("watching session_uid=%s vehicle_idx=%s last_processed=%s",
                        uid, vid, orch.last_processed_lap)
        if bundle_uid != uid:
            try:
                bundle = load_bundle_excluding(uid)
            except Exception:
                logger.exception("ML fit failed; continuing with predictions unavailable")
                bundle = None
            bundle_uid = uid
            orch.bundle = bundle
        completed = orch.tick()
        if completed:
            pulser.last_decision = completed[-1].decision
        pulser.maybe_emit(emit=True)
        if once:
            return 0
        time.sleep(poll_interval)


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
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    path = Path(args.state_file) if args.state_file else default_progress_path()
    progress = JsonFileProgress(path)
    logger.info("progress file %s", path)
    try:
        clear_live_messages()
        logger.info("cleared live message feed for UI")
    except Exception:
        logger.exception("could not clear live message feed")
    return run_loop(
        session_uid=args.session_uid,
        vehicle_idx=args.vehicle_idx,
        poll_interval=max(0.2, float(args.poll_interval)),
        from_lap=args.from_lap,
        once=bool(args.once),
        progress=progress,
        live_pulse_s=max(1.0, float(args.live_pulse)),
        telemetry_url=str(args.telemetry_url),
    )


if __name__ == "__main__":
    sys.exit(main())
