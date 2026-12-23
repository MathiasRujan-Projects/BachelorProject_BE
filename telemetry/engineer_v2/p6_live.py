"""Live P6 tick integration for the API process."""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional

from telemetry.engineer_v2.contract import PRIORITY_COMMENTARY, Dialogue
from telemetry.engineer_v2.context import RaceContextBuilder
from telemetry.engineer_v2.model_facts import merge_beside_race_facts
from telemetry.engineer_v2.p6_airgate import detector_air_decision, p6_live_enabled, p6_on_air_detectors
from telemetry.engineer_v2.p6_dedupe import (
    P6RateLimiter,
    reject_pit_instruction,
    talkback_blocking,
    v1_recent_overlap,
)
from telemetry.engineer_v2.p6_sim_air import SimAlternativeAirGate
from telemetry.engineer_v2.trace import scrub_secrets
from telemetry.engineer_v2.p6_tick import P6TickResult, P6TickThread, p6_shadow_enabled, p6_tick_enabled
from telemetry.engineer_v2.tools_registry import ToolSession, invoke_tool, tool_report_for_trace
from telemetry.engineer_v2.trace import append_trace_record, default_trace_path
from telemetry.lap_builder import find_backend_dir
from telemetry.live_message_feed import publish_live_message
from telemetry.race_brief import read_brief
from telemetry.radio_delivery import log_delivery

_LOG = logging.getLogger(__name__)
_READ_INPUTS_LOG_AT: dict[str, float] = {}
_READ_INPUTS_LOG_INTERVAL_S = 60.0


def _debug_throttled(key: str, msg: str, *args: object) -> None:
    now = time.monotonic()
    last = _READ_INPUTS_LOG_AT.get(key, 0.0)
    if now - last < _READ_INPUTS_LOG_INTERVAL_S:
        return
    _READ_INPUTS_LOG_AT[key] = now
    _LOG.debug(msg, *args)


def p6_shadow_log_path() -> Path:
    return find_backend_dir() / "logs" / "engineer_v2" / "p6_shadow.jsonl"


class P6LiveService:
    """Runs ``P6TickThread`` against shared telemetry and publishes validated lines."""

    def __init__(
        self,
        *,
        telemetry_getter: Any,
        ptt_down_getter: Any,
        tick_s: float = 1.0,
    ) -> None:
        self._telemetry_getter = telemetry_getter
        self._ptt_down_getter = ptt_down_getter
        self._dialogue = Dialogue()
        self._previous_facts = None
        self._facts_snapshot = None
        self._tool_rows_snapshot: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._rate = P6RateLimiter()
        self._sim_air = SimAlternativeAirGate()
        self._thread: Optional[P6TickThread] = None

    def start(self) -> None:
        if not p6_tick_enabled():
            return
        if self._thread is not None and self._thread.thread_alive:
            return
        self._thread = P6TickThread(tick_s=1.0, read_inputs=self._read_inputs, on_result=self._on_result)
        self._thread.start()
        _LOG.info(
            "P6 live tick started (live=%s shadow=%s on_air=%s)",
            p6_live_enabled(),
            p6_shadow_enabled(),
            ",".join(sorted(p6_on_air_detectors())),
        )

    def stop(self) -> None:
        if self._thread is not None:
            self._thread.stop()
            self._thread = None

    def _read_inputs(self) -> tuple:
        try:
            telemetry = self._telemetry_getter() or {}
        except Exception as exc:
            telemetry = {}
            _debug_throttled("telemetry", "P6 read_inputs telemetry failed: %s", exc)
        if not isinstance(telemetry, dict):
            telemetry = {}
        try:
            brief = read_brief() or {}
        except Exception as exc:
            brief = {}
            _debug_throttled("brief", "P6 read_inputs brief failed: %s", exc)
        if not isinstance(brief, dict):
            brief = {}
        builder = RaceContextBuilder()
        try:
            facts = builder.build(telemetry, brief, shadow=None)
        except Exception:
            from telemetry.engineer_v2.contract import RaceFacts

            facts = RaceFacts(session_uid=str(telemetry.get("session_uid") or ""))
        composed = merge_beside_race_facts(facts, brief=brief, telemetry=telemetry, shadow=None)
        model = composed.model
        ptt_down = False
        try:
            ptt_down = bool(self._ptt_down_getter())
        except Exception:
            ptt_down = False
        session = ToolSession(snapshot=telemetry, brief=brief, facts=facts)
        tool_rows: list[dict[str, Any]] = []
        try:
            report, latency_ms = invoke_tool("strategy_alternatives", session, {})
            tool_rows.append(tool_report_for_trace(report, latency_ms=latency_ms))
        except Exception:
            pass
        with self._lock:
            previous = self._previous_facts
            dialogue = self._dialogue
            self._facts_snapshot = facts
            self._tool_rows_snapshot = list(tool_rows)
        return previous, facts, dialogue, ptt_down, tool_rows, model

    def _on_result(self, result: P6TickResult) -> None:
        try:
            self._handle_result(result)
        except Exception:
            _LOG.exception("P6 live result handling failed")
        with self._lock:
            if self._facts_snapshot is not None:
                self._previous_facts = self._facts_snapshot

    def _append_shadow_log(self, trace: dict[str, Any]) -> None:
        path = p6_shadow_log_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(scrub_secrets(trace), ensure_ascii=True) + "\n"
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            pass

    def _handle_result(self, result: P6TickResult) -> None:
        trace = dict(result.trace_record)
        detector = None
        for row in result.candidates:
            if row.disposition != "shadow" or row.spoken_candidate:
                detector = row.detector_id
                break
        if result.candidates:
            detector = result.candidates[0].detector_id
        active = detector
        for row in result.candidates:
            if row.disposition == "kept":
                active = row.detector_id
                break
        air = detector_air_decision(
            active,
            result.candidates[0] if result.candidates else None,
        )
        guards = dict(trace.get("guards") or {})
        guards["p6_air"] = air
        trace["guards"] = guards
        trace.setdefault("candidates", [])
        for row in trace.get("candidates") or []:
            if isinstance(row, dict) and row.get("detector_id") == active:
                row["air_decision"] = air

        published = False
        dedupe_reason = None
        if result.published and result.spoken_text:
            if reject_pit_instruction(result.spoken_text):
                dedupe_reason = "pit_guard"
                guards["phase5_text"] = "rejected"
                trace["guards"] = guards
            elif talkback_blocking():
                dedupe_reason = "talkback_hold"
            elif self._rate.blocked(active or ""):
                dedupe_reason = "cooldown"
            else:
                overlap = v1_recent_overlap(
                    result.spoken_text,
                    detector_id=active or "",
                    session_uid=trace.get("session_uid"),
                )
                if overlap:
                    dedupe_reason = overlap
                elif active == "sim_alternative_loss":
                    with self._lock:
                        facts = self._facts_snapshot
                        rows = list(self._tool_rows_snapshot)
                    sim_reason = None
                    if facts is not None:
                        sim_reason = self._sim_air.block_reason(
                            session_uid=trace.get("session_uid"),
                            facts=facts,
                            tool_rows=rows,
                            spoken_text=result.spoken_text,
                        )
                    if sim_reason:
                        dedupe_reason = sim_reason
                    else:
                        published = self._publish(result, active or "", trace)
                        if published:
                            self._rate.note(active or "")
                            if facts is not None:
                                self._sim_air.note_published(
                                    session_uid=trace.get("session_uid"),
                                    facts=facts,
                                    tool_rows=rows,
                                    spoken_text=result.spoken_text,
                                )
                else:
                    published = self._publish(result, active or "", trace)
                    if published:
                        self._rate.note(active or "")

        if not published:
            trace["spoken_text"] = result.spoken_text if air == "shadow" else trace.get("spoken_text", "")
            if dedupe_reason:
                guards["reason"] = dedupe_reason
                trace["guards"] = guards
            self._append_shadow_log({**trace, "published": False, "shadow_reason": dedupe_reason or air})

        try:
            append_trace_record(trace)
        except (OSError, ValueError) as exc:
            _LOG.warning("P6 trace was not appended: %s", exc)

        if published:
            log_delivery(
                "p6_proactive",
                str(trace.get("trace_id") or "p6"),
                planner="p6",
                detector=active,
                air=air,
                path=None,
            )

    def _publish(self, result: P6TickResult, detector_id: str, trace: dict[str, Any]) -> bool:
        text = str(result.spoken_text or "").strip()
        if not text:
            return False
        lap = int(trace.get("lap") or 0)
        live_lap = lap
        try:
            _path, added = publish_live_message(
                lap_number=lap,
                live_lap=live_lap,
                text=text,
                session_uid=trace.get("session_uid"),
                kind="lap_radio",
                importance=3,
                speak=True,
                dynamic=True,
                planner="p6",
                priority=PRIORITY_COMMENTARY,
                context={
                    "p6_detector": detector_id,
                    "planner": "p6",
                    "trace_id": trace.get("trace_id"),
                },
            )
            return bool(added)
        except Exception:
            _LOG.exception("P6 proactive was not published")
            return False


_p6_service: Optional[P6LiveService] = None
_p6_lock = threading.Lock()


def get_p6_live_service() -> Optional[P6LiveService]:
    return _p6_service


def start_p6_live(*, telemetry_getter: Any, ptt_down_getter: Any) -> None:
    global _p6_service
    if not p6_tick_enabled():
        return
    with _p6_lock:
        if _p6_service is None:
            _p6_service = P6LiveService(telemetry_getter=telemetry_getter, ptt_down_getter=ptt_down_getter)
        _p6_service.start()


def stop_p6_live() -> None:
    global _p6_service
    with _p6_lock:
        if _p6_service is not None:
            _p6_service.stop()


__all__ = [
    "P6LiveService",
    "get_p6_live_service",
    "p6_shadow_log_path",
    "start_p6_live",
    "stop_p6_live",
]