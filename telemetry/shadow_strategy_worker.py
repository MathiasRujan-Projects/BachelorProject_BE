"""Background writer for shadow rejoin and opponent-strategy results.

The queue is separate from snapshot persistence. A full queue or a failed
evaluation is counted and logged. It does not change the lap decision or the radio.
"""
from __future__ import annotations

import atexit
import copy
import json
import logging
import queue
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from telemetry.opponent_strategy_shadow import evaluate_strategy
from telemetry.pit_rejoin_shadow import predict_rejoin
from telemetry.snapshot_recorder import observation_from_live, phase5_forecast_view
from telemetry.strategy_snapshot import build_snapshot

logger = logging.getLogger(__name__)

CAPACITY = 8


class ShadowStrategyWorker:
    def __init__(self, root: Path, *, enabled: bool = True, inline: bool = False) -> None:
        self.root = Path(root)
        self.enabled = enabled
        self.inline = inline
        self.queued = 0
        self.written = 0
        self.dropped = 0
        self.failed = 0
        self.duplicates = 0
        self._queue: queue.Queue = queue.Queue(maxsize=CAPACITY)
        self._thread: Optional[threading.Thread] = None
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        self._seen: set[tuple[Any, Any]] = set()

    def submit(self, job: Mapping[str, Any]) -> str:
        if not self.enabled:
            return "skipped"
        try:
            payload = copy.deepcopy(dict(job))
        except Exception:
            self.failed += 1
            logger.exception("shadow strategy copy failed")
            return "failed"
        if self.inline:
            return self._evaluate(payload)
        if self._stopping.is_set():
            self.dropped += 1
            return "dropped"
        self._ensure()
        try:
            self._queue.put_nowait(payload)
        except queue.Full:
            self.dropped += 1
            logger.warning("shadow strategy queue full; lap %s was not evaluated", payload.get("completed_lap"))
            return "dropped"
        with self._lock:
            self.queued += 1
        return "queued"

    def _ensure(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="shadow-strategy", daemon=True)
        self._thread.start()
        atexit.register(self.close)

    def close(self, timeout_s: float = 2.0) -> None:
        """Drain queued evaluations. Does not run on the racing loop."""
        self._stopping.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout_s)
        left = self._queue.qsize()
        if left:
            self.dropped += left
            logger.warning("shadow strategy stopped with %s queued evaluations not written", left)

    def _run(self) -> None:
        while not self._stopping.is_set() or not self._queue.empty():
            try:
                job = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self._evaluate(job)
            except Exception:
                self.failed += 1
                logger.exception("shadow strategy failed for lap %s", job.get("completed_lap"))
            finally:
                self._queue.task_done()

    def _evaluate(self, job: Mapping[str, Any]) -> str:
        telemetry = job.get("telemetry") if isinstance(job.get("telemetry"), dict) else None
        completed = int(job["completed_lap"])
        if not telemetry:
            return self._write(job, error="no telemetry")
        obs = observation_from_live(
            telemetry,
            completed_lap=completed,
            player_lap_time_ms=job.get("player_lap_time_ms"),
        )
        if job.get("total_laps") is not None:
            obs["session"]["total_laps"] = job["total_laps"]
        pit = job.get("pit_loss") if isinstance(job.get("pit_loss"), dict) else {}
        pit_s = None if pit.get("pit_loss_ms") is None else float(pit["pit_loss_ms"]) / 1000.0
        snap = build_snapshot(
            obs,
            completed_lap=completed,
            pit_loss_s=pit_s,
            forecast=phase5_forecast_view(job.get("forecast"), job.get("player_lap_time_ms")),
        )
        snap["decision_action"] = job.get("decision_action")
        snap["telemetry_current_lap"] = (telemetry.get("lap") or {}).get("current_lap_num")
        evidence = {
            "source": pit.get("source"),
            "reliability": pit.get("reliability"),
            "n_stops": pit.get("n_stops"),
        }
        entry = completed + 1
        rejoin = predict_rejoin(snap, pit_entry_lap=entry, pit_loss_s=pit_s, pit_loss_evidence=evidence)
        strategy = evaluate_strategy(snap, pit_loss_s=pit_s, pit_loss_evidence=evidence)
        return self._write(job, rejoin=rejoin, strategy=strategy, session_uid=snap.get("session_uid"))

    def _write(
        self,
        job: Mapping[str, Any],
        *,
        rejoin: Optional[Dict[str, Any]] = None,
        strategy: Optional[Dict[str, Any]] = None,
        session_uid: Any = None,
        error: Optional[str] = None,
    ) -> str:
        uid = session_uid if session_uid is not None else job.get("session_uid")
        folder = self.root / f"session_{uid}"
        folder.mkdir(parents=True, exist_ok=True)
        row = {
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "session_uid": uid,
            "completed_lap": job.get("completed_lap"),
            "decision_action": job.get("decision_action"),
            "source_snapshot": "decision_time_telemetry",
            "rejoin": rejoin,
            "strategy": strategy,
            "error": error,
        }
        path = folder / "shadow_strategy.jsonl"
        key = (uid, job.get("completed_lap"))
        with self._lock:
            if key in self._seen or self._file_has_lap(path, job.get("completed_lap")):
                self.duplicates += 1
                logger.info(
                    "shadow strategy session=%s lap=%s: duplicate",
                    uid,
                    job.get("completed_lap"),
                )
                return "duplicate"
            self._seen.add(key)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, separators=(",", ":")) + "\n")
            self.written += 1
            if error:
                self.failed += 1
        return "failed" if error else "written"

    @staticmethod
    def _file_has_lap(path: Path, lap: Any) -> bool:
        if not path.exists():
            return False
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("completed_lap") == lap and not row.get("error"):
                return True
        return False
