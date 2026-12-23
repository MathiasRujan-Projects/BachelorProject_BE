"""Live decision-time snapshots.

Built after a completed lap is accepted, then queued. The queue is bounded.
A full queue or a database error is counted as a failure and logged. It is
not reported as a healthy skip. The lap decision and the radio are not
touched.

The first stored row for a lap wins. A flashback that re-completes the lap
does not replace it.
"""
from __future__ import annotations

import atexit
import logging
import queue
import threading
from typing import Any, Callable, Dict, Mapping, Optional

from telemetry.shadow_undercut import evaluate
from telemetry.strategy_snapshot import build_snapshot

logger = logging.getLogger(__name__)

CAPACITY = 32


def observation_from_live(
    telemetry: Optional[Mapping[str, Any]],
    *,
    completed_lap: int,
    player_lap_time_ms: Optional[int],
) -> Dict[str, Any]:
    """Live UDP view at the decision, with the player's pace taken from lap L."""
    tel = dict(telemetry or {})
    tel["provenance"] = "live"
    idx = tel.get("player_car_index")
    progress = {
        r.get("index"): r
        for r in tel.get("cars_progress") or []
        if isinstance(r, dict)
    }
    compounds = {
        r.get("index"): r
        for r in tel.get("cars_compounds") or []
        if isinstance(r, dict)
    }
    row = progress.get(idx) or {}
    tyre = compounds.get(idx) or {}
    tel["player"] = {
        "vehicle_idx": idx,
        "position": row.get("position"),
        "compound_actual": tyre.get("tyre_compound_actual"),
        "tyre_age_laps": tyre.get("tyres_age_laps"),
        "last_lap_time_ms": player_lap_time_ms,
        "fuel_in_tank": tyre.get("fuel_in_tank"),
        "pit_status": row.get("pit_status"),
        "num_pit_stops": row.get("num_pit_stops"),
        "gap_to_car_in_front_ms": row.get("delta_to_car_in_front_ms"),
        "gap_source": row.get("delta_source") or "unavailable",
    }
    session = dict(tel.get("session") or {})
    session.setdefault("total_laps", tel.get("total_laps"))
    tel["session"] = session
    tel["decision_completed_lap"] = int(completed_lap)
    return tel


def phase5_forecast_view(
    brief: Optional[Mapping[str, Any]],
    player_lap_time_ms: Optional[int],
) -> Dict[str, Any]:
    """What Phase 5 already computed. No fresh-tyre pace is invented."""
    out: Dict[str, Any] = {
        "source": "phase5",
        "not_production_phase5": False,
        "current_pace_ms": player_lap_time_ms,
        "fresh_pace_ms": None,
        "available": bool(brief and brief.get("available")),
    }
    if brief:
        if brief.get("slope_ms_per_lap") is not None:
            out["degradation_ms_per_lap"] = brief.get("slope_ms_per_lap")
        out["completed_lap"] = brief.get("lap")
    return out


class SnapshotRecorder:
    def __init__(
        self,
        *,
        connect: Optional[Callable[[], Any]] = None,
        capacity: int = CAPACITY,
        inline: bool = False,
        enabled: bool = False,
    ) -> None:
        self.connect = connect
        self.capacity = capacity
        self.inline = inline
        self.enabled = enabled
        self._queue: queue.Queue = queue.Queue(capacity)
        self._thread: Optional[threading.Thread] = None
        self._stopping = threading.Event()
        self._closed = False
        self._lock = threading.Lock()
        self.created = 0
        self.queued = 0
        self.persisted = 0
        self.skipped = 0
        self.failed = 0
        self.dropped = 0
        self.table_present: Optional[bool] = None
        self.last_error: Optional[str] = None
        self.last_status: Optional[str] = None
        self._absent_logged = False

    def health(self) -> Dict[str, Any]:
        with self._lock:
            durable = self.table_present is True and self.failed == 0 and self.enabled
            if not self.enabled:
                status = "disabled"
            elif self.table_present is False:
                status = "table_absent"
            elif self.failed:
                status = "failing"
            elif self.table_present is True:
                status = "recording"
            else:
                status = "not_yet_confirmed"
            return {
                "enabled": self.enabled,
                "status": status,
                "durable": durable,
                "created": self.created,
                "queued": self.queued,
                "persisted": self.persisted,
                "skipped": self.skipped,
                "failed": self.failed,
                "dropped": self.dropped,
                "queue_depth": self._queue.qsize(),
                "queue_capacity": self.capacity,
                "table_present": self.table_present,
                "last_error": self.last_error,
                "last_status": self.last_status,
            }

    def close(self, timeout_s: float = 5.0) -> None:
        """Drain the queue on normal shutdown. Not called from the racing loop."""
        if self._closed:
            return
        self._stopping.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout_s)
        self._closed = True
        left = self._queue.qsize()
        if (thread is not None and thread.is_alive()) or left:
            self._fail(f"snapshot drain ended with {left} still queued")

    def submit(self, snapshot: Mapping[str, Any]) -> str:
        if self._closed:
            self._fail("snapshot recorder is closed; lap was not persisted")
            return "failed"
        if not self.enabled:
            return "disabled"
        with self._lock:
            self.created += 1
        if self.inline:
            self._persist(dict(snapshot))
            return self.last_status or "failed"
        self._ensure_thread()
        try:
            self._queue.put_nowait(dict(snapshot))
        except queue.Full:
            self._fail("snapshot queue full; lap was not persisted")
            return "failed"
        with self._lock:
            self.queued += 1
        return "queued"

    def drop_queued(self, *, session_uid: Any = None) -> int:
        """Discard queued snapshots so a new session cannot flush the old one.

        ``session_uid`` keeps that session's rows and drops every other session.
        Omit it to drop the whole queue. An item the writer has already taken
        is left to finish. This is not a persistence failure.
        """
        dropped = 0
        kept: list[dict[str, Any]] = []
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            self._queue.task_done()
            item_uid = item.get("session_uid") if isinstance(item, dict) else None
            if session_uid is not None and str(item_uid) == str(session_uid):
                kept.append(item)
                continue
            dropped += 1
        for item in kept:
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                dropped += 1
                logger.error("snapshot queue full while keeping session %s lap %s", session_uid, item.get("completed_lap"))
        if dropped:
            with self._lock:
                self.dropped += dropped
            logger.info("dropped %s queued decision snapshot(s) from an old session", dropped)
        return dropped

    def _ensure_thread(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="snapshot-recorder", daemon=True)
        self._thread.start()
        atexit.register(self.close)

    def _run(self) -> None:
        while True:
            try:
                snap = self._queue.get(timeout=0.2)
            except queue.Empty:
                if self._stopping.is_set():
                    return
                continue
            try:
                self._persist(snap)
            finally:
                self._queue.task_done()

    def _fail(self, message: str) -> None:
        with self._lock:
            self.failed += 1
            self.last_error = message
            self.last_status = "failed"
        logger.error(message)

    def _persist(self, snapshot: Mapping[str, Any]) -> None:
        if self.connect is None:
            with self._lock:
                self.skipped += 1
                self.last_status = "skipped_unconfigured"
            logger.error("snapshot recorder has no database connection; lap %s was not stored", snapshot.get("completed_lap"))
            self._log_terminal(snapshot, "skipped_unconfigured")
            return
        try:
            conn = self.connect()
        except Exception as exc:
            self._fail(f"snapshot database connection failed: {exc}")
            self._log_terminal(snapshot, "failed")
            return
        try:
            from telemetry.strategy_snapshot import write_snapshot_if_table

            status = write_snapshot_if_table(conn, snapshot)
            if status == "inserted" and getattr(conn, "autocommit", True) is False:
                conn.commit()
        except Exception as exc:
            self._fail(f"snapshot insert failed: {exc}")
            self._log_terminal(snapshot, "failed")
            return
        finally:
            try:
                conn.close()
            except Exception:
                logger.exception("snapshot connection close failed")
        with self._lock:
            self.last_status = status
            if status == "inserted":
                self.persisted += 1
                self.table_present = True
                self.last_error = None
            elif status in ("skipped_absent", "conflict"):
                self.skipped += 1
                if status == "skipped_absent":
                    self.table_present = False
            else:
                self.failed += 1
                self.last_error = status
        if status == "skipped_absent" and not self._absent_logged:
            self._absent_logged = True
            logger.error(
                "strategy_snapshot table is absent; decision snapshots are not durable. "
                "Apply database/13_strategy_snapshot.sql before the race."
            )
        elif status == "conflict":
            logger.info(
                "snapshot for session %s lap %s already stored; left unchanged",
                snapshot.get("session_uid"),
                snapshot.get("completed_lap"),
            )
        elif status not in ("inserted", "skipped_absent"):
            logger.error("snapshot writer returned %s", status)
        self._log_terminal(snapshot, status)

    def _log_terminal(self, snapshot: Mapping[str, Any], status: str) -> None:
        """Log the database result. ``inserted`` is only reached after the write commits."""
        label = {
            "inserted": "inserted",
            "conflict": "duplicate",
            "skipped_absent": "skipped",
            "skipped_unconfigured": "skipped",
            "rejected_synthetic": "failed",
            "failed": "failed",
        }.get(status, status)
        logger.info(
            "decision snapshot session=%s lap=%s: %s",
            snapshot.get("session_uid"),
            snapshot.get("completed_lap"),
            label,
        )


def capture_decision_snapshot(
    recorder: SnapshotRecorder,
    *,
    telemetry: Optional[Mapping[str, Any]],
    session_uid: Optional[int],
    completed_lap: int,
    player_lap_time_ms: Optional[int],
    forecast_brief: Optional[Mapping[str, Any]],
    pit_loss: Optional[Mapping[str, Any]],
    decision_action: Optional[str],
    total_laps: Optional[int],
) -> str:
    """Build one snapshot and queue it. Never raises."""
    try:
        if not telemetry:
            snap = {
                "schema_version": "strategy_snapshot_v1",
                "provenance": "live",
                "session_uid": session_uid,
                "session_time": None,
                "completed_lap": int(completed_lap),
                "available": False,
                "missing": ["live_telemetry"],
                "opponents": [],
                "shadow_pit_timing": {
                    "status": "insufficient_evidence",
                    "recommendation": "insufficient_evidence",
                    "reasons": ["no live telemetry at the decision"],
                },
            }
            return recorder.submit(snap)
        obs = observation_from_live(
            telemetry,
            completed_lap=completed_lap,
            player_lap_time_ms=player_lap_time_ms,
        )
        if total_laps is not None:
            obs["session"]["total_laps"] = total_laps
        pit_s = None
        evidence = None
        if pit_loss and pit_loss.get("pit_loss_ms") is not None:
            pit_s = float(pit_loss["pit_loss_ms"]) / 1000.0
            evidence = {
                "source": pit_loss.get("source"),
                "reliability": pit_loss.get("reliability"),
                "n_stops": pit_loss.get("n_stops"),
                "track": pit_loss.get("track"),
            }
        snap = build_snapshot(
            obs,
            completed_lap=completed_lap,
            pit_loss_s=pit_s,
            forecast=phase5_forecast_view(forecast_brief, player_lap_time_ms),
        )
        snap["available"] = True
        snap["pit_loss_evidence"] = evidence
        snap["decision_action"] = decision_action
        snap["telemetry_current_lap"] = (telemetry.get("lap") or {}).get("current_lap_num")
        causal = {k: v for k, v in snap.items() if k != "shadow_pit_timing"}
        try:
            shadow = evaluate(causal)
        except Exception as exc:
            logger.exception("shadow pit timing failed for lap %s", completed_lap)
            shadow = {
                "status": "insufficient_evidence",
                "recommendation": "insufficient_evidence",
                "reasons": [f"shadow failed: {exc}"],
            }
        snap["shadow_pit_timing"] = shadow
        return recorder.submit(snap)
    except Exception as exc:
        logger.exception("decision snapshot failed for lap %s", completed_lap)
        recorder._fail(f"snapshot build failed: {exc}")
        return "failed"
