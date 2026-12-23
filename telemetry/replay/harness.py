"""Replay harness. Module-level functions are the ``contract.Harness`` entry points.

Processed scenarios play lap rows through ``LiveOrchestrator`` and
``MemoryLapSource``. Radio is the real rules path (``F1_RADIO_PLANNER=rules``)
with playback left on the feed: nothing calls ElevenLabs. Talkback, when a
scenario lists ``talkback_script``, is the V2 dispatch path with scripted
text in place of STT and with the LLM and TTS mocked. The result is labelled
``simulated interaction``.

The recipe smoke still sends datagrams from this module. Speed runs do not:
they hand a capture to ``ReplayPlayer`` and let that player pace the send.
The completed-lap engineer is not run on UDP: it needs Postgres ``race_state``
rows, and this harness does not write them.

A recovery fixture patches ``simulate`` and ``forecast`` the way
``tests/test_session_recovery.py`` does, and that patch is listed in
``components_bypassed``. Synthetic JSONL races call the real Phase 5
``fit_prior``, ``forecast`` and ``simulate``, with the shipped pit-window
calibration. The prior is fit on laps ``1..L`` of that file only.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import socket
import struct
import shutil
import subprocess
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator, Sequence

from telemetry.live_race_engineer import (
    LiveOrchestrator,
    MemoryLapSource,
    MemoryProgress,
    react_to_track_events,
)
from telemetry.parser import (
    HEADER_FORMAT,
    PACKET_ID_EVENT,
    PACKET_ID_LAP_DATA,
    PACKET_ID_SESSION,
    SESSION_2026_SIZE,
)
from telemetry.pit_window import load_for_model
from telemetry.replay import assertions as _assertions  # noqa: F401  (registers checks)
from telemetry.replay import report as report_mod
from telemetry.replay.clock import TIMING_NOTE, WALL_CLOCK_COMPONENTS, ReplayClock
from telemetry.replay.contract import (
    PACKET_ID_OFFSET,
    PACE_SESSION_TIME,
    PROCESSED_BYPASS,
    REPORT_FILENAME,
    COVERAGE_NONE,
    COVERAGE_PARTIAL,
    COVERAGE_REAL,
    COVERAGE_SYNTHETIC,
    COVERAGES,
    RESULT_FAIL,
    RESULT_PASS,
    RESULT_SKIP,
    SEVERITY_FAIL,
    AssertionResult,
    CaptureMetadata,
    CaptureRecord,
    Fidelity,
    LapProcessed,
    RadioEvent,
    ReplayContractError,
    ReplayReport,
    Scenario,
    assert_safe_target,
    get_assertion,
    require_isolated_db,
    write_header,
    write_record,
)
from telemetry.replay.player import ReplayPlayer
from telemetry.replay.processed import ProcessedSource, load_processed, resolve_source
from telemetry.session_lifecycle import get_lifecycle, reset_lifecycle
from telemetry.state import TelemetryState
from telemetry.strategy_model import fit_prior
from telemetry.strategy_sim import engineer_model_name
from telemetry.track_status import TrackStatusWatcher
from telemetry.udp_listener import UdpTelemetryListener

_PG_ON = frozenset({"1", "true", "yes", "on"})
_RADIO_CLOCK = 1_700_000_000.0
_KNOWN_PACKET_IDS = frozenset(
    {0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12, 13, 15, 16}
)
_LAP_DATA_CAR = 57


class _ErrorLog(logging.Handler):
    """Keep logger.exception records. Ordinary logs are not failures."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.rows: list[dict[str, Any]] = []

    def emit(self, record: logging.LogRecord) -> None:
        if not record.exc_info:
            return
        exc_type = record.exc_info[0]
        name = exc_type.__name__ if exc_type is not None else "error"
        message = record.getMessage()
        # The recovery fixture raises this on purpose. The orchestrator catches
        # it and holds the lap. It is recorded, and it is not an unexpected failure.
        kind = "handled" if "completed-lap read failed" in message else "exception"
        self.rows.append(
            {
                "kind": kind,
                "type": name,
                "message": message,
                "logger": record.name,
            }
        )


def _backend_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _uniq(items: Sequence[str]) -> tuple[str, ...]:
    seen: list[str] = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return tuple(seen)


def _token(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if any(char.isspace() for char in text):
        text = "_".join(text.split())
    return text


def _code_sha() -> str | None:
    try:
        output = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=_backend_root(),
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = output.decode("utf-8").strip()
    if not text or any(char.isspace() for char in text):
        return None
    return text


def _latency(samples: Sequence[float]):
    from telemetry.replay.contract import LatencyStats

    if not samples:
        return LatencyStats()
    ordered = sorted(float(sample) for sample in samples)

    def pct(fraction: float) -> float:
        if len(ordered) == 1:
            return ordered[0]
        index = (len(ordered) - 1) * fraction
        low = int(index)
        high = min(len(ordered) - 1, low + (0 if index == low else 1))
        if low == high:
            return ordered[low]
        weight = index - low
        return ordered[low] * (1.0 - weight) + ordered[high] * weight

    return LatencyStats(
        count=len(ordered),
        min=round(ordered[0], 3),
        max=round(ordered[-1], 3),
        mean=round(sum(ordered) / len(ordered), 3),
        p50=round(pct(0.5), 3),
        p95=round(pct(0.95), 3),
    )


def _recovery_helpers() -> Any:
    """The recovery test's snapshot and simulate helpers. Not copied."""
    path = _backend_root() / "tests" / "test_session_recovery.py"
    spec = importlib.util.spec_from_file_location("replay_recovery_helpers", path)
    if spec is None or spec.loader is None:
        raise ReplayContractError(f"cannot load recovery helpers from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _udp_engineer_skip_reason() -> str:
    """Why the completed-lap engineer does not run on a UDP scenario."""
    reason = (
        "The engineer's completed-lap path needs Postgres race_state rows and "
        "is not exercised in UDP mode. Sinks stay off, so this replay does not "
        "write those rows (contract.require_isolated_db)."
    )
    enabled = os.environ.get("F1_PG_ENABLED")
    if enabled is None or enabled.strip().lower() not in _PG_ON:
        return reason + " F1_PG_ENABLED is off."
    try:
        require_isolated_db()
    except Exception as exc:
        return reason + " " + str(exc)
    return (
        reason
        + " F1_PG_DATABASE names an isolated database, but this capture has no "
        "race_state rows and the sink is not started."
    )


@contextmanager
def _radio_sandbox(root: Path) -> Iterator[dict[str, Any]]:
    """Point the real radio feed and delivery log at ``root``. Block paid APIs."""
    import urllib.request
    from unittest import mock

    from telemetry.radio_delivery import delivery_log_to

    feed = root / "live_messages.json"
    brief = root / "race_brief.json"
    delivery = root / "radio_delivery.jsonl"
    root.mkdir(parents=True, exist_ok=True)
    for stale in (brief, feed, delivery):
        stale.unlink(missing_ok=True)
    holder: dict[str, Any] = {"telemetry": None, "feed": feed, "brief": brief, "delivery": delivery}
    saved: dict[str, str | None] = {}
    updates = {
        "F1_RADIO_PLANNER": "rules",
        "F1_RADIO_GROW": "0",
        "F1_LIVE_DIAG": "0",
        "RACE_ENGINEER_CONVERSATION_VERSION": "v2",
    }
    cleared = ("ELEVENLABS_API_KEY", "OPENAI_API_KEY", "ELEVENLABS_VOICE_ID")
    for key, value in updates.items():
        saved[key] = os.environ.get(key)
        os.environ[key] = value
    for key in cleared:
        saved[key] = os.environ.get(key)
        os.environ.pop(key, None)

    real_open = urllib.request.urlopen

    def _guarded(url: Any, *args: Any, **kwargs: Any) -> Any:
        target = url if isinstance(url, str) else getattr(url, "full_url", str(url))
        lowered = target.lower()
        if "elevenlabs" in lowered or "api.openai.com" in lowered:
            raise RuntimeError("replay blocked a paid API call")
        return real_open(url, *args, **kwargs)

    def _fetch(_url: str = "") -> Any:
        return holder["telemetry"]

    patches = [
        mock.patch("telemetry.race_brief.brief_path", return_value=brief),
        mock.patch("telemetry.live_message_feed.live_messages_path", return_value=feed),
        mock.patch("telemetry.radio_delivery.time.time", return_value=_RADIO_CLOCK),
        mock.patch("telemetry.live_race_engineer.fetch_live_telemetry", side_effect=_fetch),
        mock.patch("urllib.request.urlopen", side_effect=_guarded),
        mock.patch("builtins.print", lambda *args, **kwargs: None),
    ]
    for patch in patches:
        patch.start()
    try:
        with delivery_log_to(delivery):
            yield holder
    finally:
        for patch in reversed(patches):
            patch.stop()
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _exception_row(exc: BaseException, *, where: str) -> dict[str, Any]:
    return {
        "kind": "exception",
        "type": type(exc).__name__,
        "message": str(exc),
        "where": where,
    }


def _voice_row() -> dict[str, Any]:
    return {
        "kind": "voice",
        "dynamic_tts": False,
        "system_tts": False,
        "voice_id": None,
        "operational_promoted": False,
        "phase8_action_source": False,
    }


def _collect_radio(feed: Path, delivery: Path, *, session_time: float | None) -> tuple[list[RadioEvent], list[dict[str, Any]]]:
    from telemetry.live_message_feed import read_live_messages

    events: list[RadioEvent] = []
    timing: list[dict[str, Any]] = []
    payload = read_live_messages(feed)
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        event_id = _token(message.get("event_id"))
        if not event_id:
            continue
        context = message.get("context") if isinstance(message.get("context"), dict) else {}
        code = _token(context.get("radio_code") or message.get("radio_code"))
        # RadioEvent.code may contain spaces and punctuation. Keep the raw code
        # when it is a single line; fall back to the token if it is not.
        raw_code = context.get("radio_code") or message.get("radio_code")
        if isinstance(raw_code, str) and raw_code.strip() == raw_code and "\n" not in raw_code:
            code = raw_code or None
        priority = message.get("priority")
        try:
            priority_int = None if priority is None else int(priority)
        except (TypeError, ValueError):
            priority_int = None
        outcome = _token(message.get("playback")) or "queued"
        events.append(
            RadioEvent(event_id=event_id, code=code, priority=priority_int, outcome=outcome)
        )
        lap = message.get("lap_number")
        timing.append(
            {
                "kind": "radio_timing",
                "code": code or "none",
                "lap": None if lap is None else int(lap),
                "t_session": session_time,
                "event_id": event_id,
                "outcome": outcome,
            }
        )
    if delivery.is_file():
        for line in delivery.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict) or row.get("state") != "duplicate":
                continue
            event_id = _token(row.get("event_id"))
            if not event_id:
                continue
            events.append(RadioEvent(event_id=event_id, code=None, priority=None, outcome="duplicate"))
    return events, timing


def _talkback_script(scenario: Scenario) -> list[dict[str, Any]]:
    script = scenario.expected.get("talkback_script")
    if not isinstance(script, list):
        return []
    turns = []
    for item in script:
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            turns.append(item)
    return turns


def _run_talkback(
    scenario: Scenario,
    *,
    telemetry: dict[str, Any] | None,
    last_action: str | None,
    last_lap: int | None,
) -> list[dict[str, Any]]:
    """Scripted driver questions through V2. STT, LLM and TTS stay mocked."""
    from telemetry.race_brief import read_brief
    from telemetry.voice_talkback.context import build_context
    from telemetry.voice_talkback.dispatch import answer_driver_request

    rows: list[dict[str, Any]] = []
    for index, item in enumerate(_talkback_script(scenario)):
        text = str(item["text"])
        lap = item.get("lap")
        try:
            lap_number = int(lap) if lap is not None else last_lap
        except (TypeError, ValueError):
            lap_number = last_lap
        transcript = text  # scripted STT: the scenario text is the transcript
        ctx = build_context(telemetry or {}, read_brief(), None)
        if last_action:
            ctx.action = last_action
        if lap_number is not None:
            ctx.completed_lap = lap_number
            ctx.live_lap = lap_number + 1

        def _llm(_question: str) -> None:
            return None

        spoken = answer_driver_request(
            transcript,
            ctx,
            llm=_llm,
            version="v2",
            source="typed",
            turn_id=f"lap{lap_number or 0}q{index}",
        )
        details = spoken.details if isinstance(spoken.details, dict) else {}
        conversation = details.get("conversation") if isinstance(details.get("conversation"), dict) else {}
        delivery = conversation.get("delivery") if isinstance(conversation.get("delivery"), dict) else {}
        advisory = details.get("advisory") if isinstance(details.get("advisory"), dict) else {}
        phase10 = advisory.get("phase10") if isinstance(advisory.get("phase10"), dict) else {}
        try:
            priority = int(delivery.get("priority"))
        except (TypeError, ValueError):
            priority = 20
        rows.append(
            {
                "kind": "talkback",
                "label": "simulated interaction",
                "lap": lap_number,
                "question": text,
                "stt": "scripted",
                "llm": "mocked",
                "tts": "mocked",
                "answer": spoken.text,
                "priority": priority,
                "action": None,
                "pit_action": False,
                "quoted_action": advisory.get("quoted_action"),
                "operational_promoted": phase10.get("operational_promoted") is True,
                "phase8_action_source": False,
                "dynamic_tts": False,
                "system_tts": False,
                "voice_id": None,
                "event_id": delivery.get("event_id"),
            }
        )
    return rows


def _decision_row(
    result: Any,
    *,
    waited: int,
    compound: int | None,
    pit_this_lap: bool,
    suppressed: bool,
    simulate_mode: str,
) -> dict[str, Any]:
    decision = result.decision if isinstance(result.decision, dict) else {}
    strategy = result.strategy if isinstance(result.strategy, dict) else {}
    call = strategy.get("call")
    action = _token(decision.get("action"))
    available = bool(strategy.get("available")) and call in ("BOX", "STAY_OUT")
    return {
        "kind": "lap_decision",
        "lap": int(result.lap_number),
        "action": action,
        "source": "phase5" if available else "decision_engine",
        "phase5_call": call if isinstance(call, str) else None,
        "phase5_simulate": simulate_mode,
        "phase8_action_source": False,
        "operational_promoted": False,
        "waited_polls": int(waited),
        "compound": compound,
        "pit_this_lap": bool(pit_this_lap),
        "battle_suppressed": bool(suppressed),
    }


def _battle_suppressed() -> bool:
    from telemetry.race_brief import read_brief

    brief = read_brief()
    if brief.get("suppressed") == "active_battle":
        return True
    reasons = brief.get("reasons")
    if isinstance(reasons, list):
        for reason in reasons:
            if isinstance(reason, dict) and reason.get("suppressed") == "active_battle":
                return True
    return False


def _observe_waits(orch: LiveOrchestrator, waits: dict[int, int]) -> None:
    for lap, polls in getattr(orch, "_wait_polls", {}).items():
        try:
            waits[int(lap)] = max(waits.get(int(lap), 0), int(polls))
        except (TypeError, ValueError):
            continue


class _SessionClock:
    """Advance a ReplayClock by game session time. Speed does not change the reading."""

    def __init__(self, clock: ReplayClock, speed: float) -> None:
        self.clock = clock
        self.speed = speed
        self.last: float | None = None

    def see(self, telemetry: dict[str, Any] | None) -> None:
        if not isinstance(telemetry, dict):
            return
        raw = telemetry.get("session_time")
        if not isinstance(raw, (int, float)) or isinstance(raw, bool):
            return
        current = float(raw)
        previous = 0.0 if self.last is None else self.last
        if current < previous:
            return
        self.clock.advance_session(current - previous, speed=self.speed)
        self.last = current


def _cumulative_lap_seconds(snapshots: Sequence[Any], lap: int) -> float:
    """Session seconds from stored lap times. The JSONL file has no session clock."""
    total = 0.0
    for snap in snapshots:
        if snap.lap_number > lap or snap.lap_time_ms is None:
            continue
        total += float(snap.lap_time_ms) / 1000.0
    return total


def _play_recovery(
    source: ProcessedSource,
    holder: dict[str, Any],
    *,
    session_clock: _SessionClock | None = None,
) -> dict[str, Any]:
    """Drive a recovery script through the real orchestrator.

    Snapshot construction and the fixed Phase 5 plan come from the recovery
    test helpers. ``simulate`` and ``forecast`` are patched, and that is
    recorded as a bypass. ``decision_engine.decide`` still runs.
    """
    from unittest import mock

    script = source.recovery or {}
    helpers = _recovery_helpers()
    snaps: list[Any] = []
    src = MemoryLapSource(
        snaps,
        session_uid=int(script["session_uid"]),
        vehicle_idx=int(script["vehicle_idx"]),
        total_laps=int(script["total_laps"]) if script.get("total_laps") is not None else None,
    )
    orch = LiveOrchestrator(
        source=src,
        progress=MemoryProgress(),
        bundle=None,
        emit=True,
        strategy_prior=object(),
        **({} if session_clock is None else {"clock": session_clock.clock}),
    )
    watcher = TrackStatusWatcher()
    latencies: list[float] = []
    waits: dict[int, int] = {}
    decisions: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    laps: list[LapProcessed] = []
    backlog = 0
    last_action: str | None = None
    last_lap: int | None = None
    holder["telemetry"] = _recovery_poll(script, lap=1, session_time=0.0)
    if session_clock is not None:
        session_clock.see(holder["telemetry"])
    orch.update_field(holder["telemetry"])
    react_to_track_events(
        watcher,
        holder["telemetry"],
        emit=True,
        on_event=orch.note_track_event,
    )

    patches = [
        mock.patch("telemetry.live_race_engineer.forecast", return_value={"available": False}),
        mock.patch("telemetry.live_race_engineer.simulate", side_effect=helpers._stay_out_sim),
    ]
    for patch in patches:
        patch.start()
    try:
        for step in script.get("steps") or []:
            op = step.get("op")
            if op == "seed":
                orch.progress.set(src.session_uid, src.vehicle_idx, int(step["last_processed"]))
            elif op == "complete":
                for lap in step["laps"]:
                    src._all.append(helpers._snap(script, int(lap), step))
                    src.complete(int(lap))
            elif op == "complete_untimed":
                src.complete(int(step["lap"]))
            elif op == "red_flag":
                holder["telemetry"] = _recovery_poll(
                    script,
                    lap=int(step["lap"]),
                    session_time=1.0,
                    event={"event_type": "RDFL", "timestamp": 1.0, "event_details": {}},
                )
                if session_clock is not None:
                    session_clock.see(holder["telemetry"])
                orch.update_field(holder["telemetry"])
                react_to_track_events(
                    watcher,
                    holder["telemetry"],
                    emit=True,
                    on_event=orch.note_track_event,
                )
            elif op == "restart":
                holder["telemetry"] = _recovery_poll(
                    script,
                    lap=int(step["lap"]),
                    session_time=2.0,
                    event={"event_type": "LGOT", "timestamp": 2.0, "event_details": {}},
                )
                if session_clock is not None:
                    session_clock.see(holder["telemetry"])
                orch.update_field(holder["telemetry"])
                react_to_track_events(
                    watcher,
                    holder["telemetry"],
                    emit=True,
                    on_event=orch.note_track_event,
                )
            elif op == "read_failure":
                src.fail_newest = True
            elif op == "hide_completed":
                src.hide_completed = True
            elif op == "show_completed":
                src.hide_completed = False
                src.fail_newest = False
            elif op == "tick":
                try:
                    newest = src.newest_completed_lap() or 0
                except Exception:
                    newest = orch.last_processed_lap or 0
                last = orch.last_processed_lap or 0
                backlog = max(backlog, max(0, int(newest) - int(last)))
                before = set(orch._skipped)
                started = time.perf_counter()
                emitted = orch.tick()
                elapsed = (time.perf_counter() - started) * 1000.0
                latencies.append(elapsed)
                _observe_waits(orch, waits)
                src.fail_newest = False
                suppressed = _battle_suppressed()
                for result in emitted:
                    compound, pit_this_lap = _lap_facts(src, result.lap_number)
                    decisions.append(
                        _decision_row(
                            result,
                            waited=waits.get(result.lap_number, 0),
                            compound=compound,
                            pit_this_lap=pit_this_lap,
                            suppressed=suppressed,
                            simulate_mode="patched",
                        )
                    )
                    radio = result.radio if isinstance(result.radio, dict) else {}
                    laps.append(
                        LapProcessed(
                            lap=int(result.lap_number),
                            action=_token((result.decision or {}).get("action")),
                            radio_code=_radio_code(radio),
                        )
                    )
                    last_action = _token((result.decision or {}).get("action"))
                    last_lap = int(result.lap_number)
                for key in set(orch._skipped) - before:
                    skipped.append(
                        {
                            "kind": "lap_skipped",
                            "lap": int(key[2]),
                            "waited_polls": waits.get(int(key[2]), 0),
                            "operational_promoted": False,
                            "phase8_action_source": False,
                        }
                    )
            elif op == "telemetry" and isinstance(step.get("telemetry"), dict):
                holder["telemetry"] = step["telemetry"]
                orch.update_field(holder["telemetry"])
                react_to_track_events(
                    watcher,
                    holder["telemetry"],
                    emit=True,
                    on_event=orch.note_track_event,
                )
            else:
                raise ReplayContractError(f"unknown recovery step {op}")
    finally:
        for patch in reversed(patches):
            patch.stop()
    return {
        "laps": laps,
        "decisions": decisions,
        "skipped": skipped,
        "latencies": latencies,
        "backlog": backlog,
        "last_action": last_action,
        "last_lap": last_lap,
        "simulate_mode": "patched",
    }


def _recovery_poll(
    script: dict[str, Any],
    *,
    lap: int,
    session_time: float,
    event: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Telemetry dict for the track-status watcher. Times match the recovery test."""
    recent = [event] if event else []
    track = script.get("track")
    return {
        "session_uid": int(script["session_uid"]),
        "player_car_index": int(script["vehicle_idx"]),
        "session_time": session_time,
        "lap": {"current_lap_num": int(lap), "car_position": 3},
        "session": {
            "track_name": track,
            "total_laps": script.get("total_laps"),
            "session_type": 15,
            "track_id": 17 if track == "Austria" else None,
            "safety_car_status": 0,
        },
        "session_data": {"safety_car_status": 0, "session_type": 15},
        "race_state": {"lap_number": int(lap), "position": 3, "pit_status": 0},
        "events_recent": recent,
        "car_damage": {},
    }


def _lap_facts(source: MemoryLapSource, lap: int) -> tuple[int | None, bool]:
    for snap in source.snapshots():
        if snap.lap_number == lap:
            return snap.compound_at_start, bool(snap.pit_this_lap)
    return None, False


def _prepare_radio_sandbox(root: Path) -> None:
    """Remove leftover radio feed files from an earlier run into the same ``--out`` folder."""
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)


def _append_tick_emissions(
    emitted: Sequence[Any],
    *,
    orch: LiveOrchestrator,
    src: MemoryLapSource,
    waits: dict[int, int],
    decisions: list[dict[str, Any]],
    laps: list[LapProcessed],
    simulate_mode: str,
) -> tuple[str | None, int | None]:
    """Record orchestrator decisions from one ``tick()`` (including decider catch-up)."""
    last_action: str | None = None
    last_lap: int | None = None
    suppressed = _battle_suppressed()
    for result in emitted:
        compound, pit_this_lap = _lap_facts(src, result.lap_number)
        decisions.append(
            _decision_row(
                result,
                waited=waits.get(result.lap_number, 0),
                compound=compound,
                pit_this_lap=pit_this_lap,
                suppressed=suppressed,
                simulate_mode=simulate_mode,
            )
        )
        radio = result.radio if isinstance(result.radio, dict) else {}
        laps.append(
            LapProcessed(
                lap=int(result.lap_number),
                action=_token((result.decision or {}).get("action")),
                radio_code=_radio_code(radio),
            )
        )
        last_action = _token((result.decision or {}).get("action"))
        last_lap = int(result.lap_number)
    return last_action, last_lap


def _install_tick_recorder(
    orch: LiveOrchestrator,
    *,
    src: MemoryLapSource,
    waits: dict[int, int],
    decisions: list[dict[str, Any]],
    laps: list[LapProcessed],
    latencies: list[float],
    simulate_mode: str,
    state: dict[str, Any],
) -> None:
    """Wrap ``tick`` so decider catch-up emissions are recorded in the replay report."""

    original = orch.tick

    def _recording_tick() -> list[Any]:
        started = time.perf_counter()
        emitted = original()
        latencies.append((time.perf_counter() - started) * 1000.0)
        _observe_waits(orch, waits)
        last_action, last_lap = _append_tick_emissions(
            emitted,
            orch=orch,
            src=src,
            waits=waits,
            decisions=decisions,
            laps=laps,
            simulate_mode=simulate_mode,
        )
        if last_action is not None:
            state["last_action"] = last_action
        if last_lap is not None:
            state["last_lap"] = last_lap
        return emitted

    orch.tick = _recording_tick  # type: ignore[method-assign]


def _radio_code(radio: dict[str, Any]) -> str | None:
    raw = radio.get("radio_code")
    if not isinstance(raw, str) or raw.strip() != raw or raw == "" or any(ch.isspace() for ch in raw):
        return None
    return raw


def _memory_progress_for_source(source: ProcessedSource) -> MemoryProgress:
    """Seed progress when a trimmed window starts after lap 1 (REAL_PROCESSED exports)."""
    store = MemoryProgress()
    first_lap = min((snap.lap_number for snap in source.snapshots), default=1)
    if (
        first_lap > 1
        and source.session_uid is not None
        and source.vehicle_idx is not None
    ):
        store.set(int(source.session_uid), int(source.vehicle_idx), first_lap - 1)
    return store


def _play_jsonl(
    source: ProcessedSource,
    holder: dict[str, Any],
    *,
    session_clock: _SessionClock | None = None,
) -> dict[str, Any]:
    """Real Phase 5 on synthetic laps. The prior sees only laps up to the one being decided."""
    calibration = load_for_model(engineer_model_name(None, None))
    src = MemoryLapSource(
        list(source.snapshots),
        session_uid=int(source.session_uid or 0),
        vehicle_idx=int(source.vehicle_idx or 0),
        gaps=dict(source.gaps),
        total_laps=source.total_laps,
    )
    orch = LiveOrchestrator(
        source=src,
        progress=_memory_progress_for_source(source),
        bundle=None,
        emit=True,
        strategy_prior=fit_prior([]),
        pit_window=calibration,
        **({} if session_clock is None else {"clock": session_clock.clock}),
    )
    watcher = TrackStatusWatcher()
    latencies: list[float] = []
    waits: dict[int, int] = {}
    decisions: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    laps: list[LapProcessed] = []
    backlog = 0
    tick_state: dict[str, Any] = {"last_action": None, "last_lap": None}
    _install_tick_recorder(
        orch,
        src=src,
        waits=waits,
        decisions=decisions,
        laps=laps,
        latencies=latencies,
        simulate_mode="real",
        state=tick_state,
    )
    for snap in source.snapshots:
        orch.strategy_prior = fit_prior([row for row in source.snapshots if row.lap_number <= snap.lap_number])
        src.complete(snap.lap_number)
        telemetry = source.telemetry_by_lap.get(snap.lap_number)
        if telemetry is not None and session_clock is not None:
            telemetry = dict(telemetry)
            telemetry["session_time"] = _cumulative_lap_seconds(source.snapshots, snap.lap_number)
            session_clock.see(telemetry)
        holder["telemetry"] = telemetry
        if telemetry:
            orch.update_field(telemetry)
            react_to_track_events(
                watcher,
                telemetry,
                emit=True,
                on_event=orch.note_track_event,
                decider=orch.track_decision,
                red_decider=orch.red_flag_decision,
            )
        newest = src.newest_completed_lap() or 0
        last = orch.last_processed_lap or 0
        backlog = max(backlog, max(0, int(newest) - int(last)))
        before = set(orch._skipped)
        orch.tick()
        for key in set(orch._skipped) - before:
            skipped.append(
                {
                    "kind": "lap_skipped",
                    "lap": int(key[2]),
                    "waited_polls": waits.get(int(key[2]), 0),
                    "operational_promoted": False,
                    "phase8_action_source": False,
                }
            )
    return {
        "laps": laps,
        "decisions": decisions,
        "skipped": skipped,
        "latencies": latencies,
        "backlog": backlog,
        "last_action": tick_state.get("last_action"),
        "last_lap": tick_state.get("last_lap"),
        "simulate_mode": "real",
        "pit_window": calibration is not None,
    }


def _run_processed(
    scenario: Scenario,
    holder: dict[str, Any],
    *,
    session_clock: _SessionClock | None = None,
) -> dict[str, Any]:
    through = scenario.expected.get("through_lap")
    limit = int(through) if isinstance(through, int) else None
    source = load_processed(scenario.source_path).limited(limit)
    if source.kind == "recovery":
        played = _play_recovery(source, holder, session_clock=session_clock)
        bypassed = [
            *PROCESSED_BYPASS,
            "phase5_simulate",
            "phase5_forecast",
            "red_flag_strategy",
            "elevenlabs",
            "system_tts",
            "postgres",
            "phase8",
            "phase10",
        ]
        exercised = [
            "live_orchestrator",
            "memory_lap_source",
            "decision_engine",
            "radio_orchestrator",
            "radio_delivery",
            "track_status",
        ]
        note = (
            "Phase 5 simulate and forecast are patched with the recovery test's "
            "fixed plan. decision_engine.decide still runs. The fixture covers "
            "only the laps in its steps."
        )
    elif source.kind == "jsonl":
        played = _play_jsonl(source, holder, session_clock=session_clock)
        bypassed = [*PROCESSED_BYPASS, "elevenlabs", "system_tts", "postgres", "phase8", "phase10"]
        exercised = [
            "live_orchestrator",
            "memory_lap_source",
            "decision_engine",
            "phase5_simulate",
            "phase5_forecast",
            "pit_window",
            "radio_orchestrator",
            "radio_delivery",
        ]
        note = source.notes + (
            " The Phase 5 prior is fit_prior on laps 1..L of this file only, "
            "so later stints are not visible early. Other races are not loaded: "
            "that read is Postgres. Pit loss is the simulator default."
        )
    else:
        raise ReplayContractError(f"unsupported processed source kind {source.kind}")
    session_time = None
    telemetry = holder.get("telemetry")
    if isinstance(telemetry, dict) and isinstance(telemetry.get("session_time"), (int, float)):
        session_time = float(telemetry["session_time"])
    radio, timing = _collect_radio(holder["feed"], holder["delivery"], session_time=session_time)
    talkback = _run_talkback(
        scenario,
        telemetry=telemetry if isinstance(telemetry, dict) else None,
        last_action=played.get("last_action"),
        last_lap=played.get("last_lap"),
    )
    if talkback:
        exercised.append("talkback_v2")
    transitions = [
        {
            "kind": "source",
            "synthetic": source.synthetic,
            "label": source.label,
            "version": source.version,
            "laps_in_file": source.laps_in_file,
            "laps_played": len(played["laps"]),
            "notes": note,
        },
        {
            "kind": "lifecycle",
            "created": False,
            "session_count": 0,
            "from": None,
            "to": None,
            "reason": "processed mode does not create a UDP session",
            "session_uid": None if source.session_uid_unsigned is None else str(source.session_uid_unsigned),
        },
        *played["decisions"],
        *played["skipped"],
        *timing,
        _voice_row(),
    ]
    if session_clock is not None:
        reading = session_clock.clock.time()
        transitions.append(
            {
                "kind": "speed",
                "requested_speed": session_clock.speed,
                "pace": PACE_SESSION_TIME,
                "clock": "ReplayClock",
                "clock_reading_s": reading,
                "wall_clock_components": list(WALL_CLOCK_COMPONENTS),
                "timing_note": TIMING_NOTE,
                "session_time_source": (
                    "fixture session_time"
                    if source.kind == "recovery"
                    else "sum of stored lap_time_ms; the JSONL has no session clock"
                ),
            }
        )
    return {
        "packets_sent": 0,
        "packets_parsed": 0,
        "unknown_packet_ids": [],
        "laps": played["laps"],
        "transitions": transitions,
        "radio": radio,
        "talkback": talkback,
        "exceptions": [],
        "latencies": played["latencies"],
        "backlog": played["backlog"],
        "exercised": exercised,
        "bypassed": bypassed,
    }


def _header(packet_id: int, uid: int, session_time: float, player: int = 0) -> bytes:
    return struct.pack(HEADER_FORMAT, 2026, 26, 1, 0, 1, packet_id, uid, float(session_time), 1, 1, player, 255)


def _session_datagram(uid: int, session_time: float, *, track_id: int, total_laps: int, session_type: int) -> bytes:
    body = bytearray(SESSION_2026_SIZE - 29)
    body[3] = total_laps & 0xFF
    body[6] = session_type & 0xFF
    struct.pack_into("<b", body, 7, int(track_id))
    return _header(PACKET_ID_SESSION, uid, session_time) + bytes(body)


def _lap_datagram(uid: int, session_time: float, lap_number: int, *, player: int = 0) -> bytes:
    body = bytearray(_LAP_DATA_CAR)
    struct.pack_into("<I", body, 0, 80_000)
    body[32] = 1
    body[33] = lap_number & 0xFF
    body[45] = 2
    return _header(PACKET_ID_LAP_DATA, uid, session_time, player) + bytes(body)


def _event_datagram(uid: int, session_time: float, code: bytes) -> bytes:
    return _header(PACKET_ID_EVENT, uid, session_time) + code + bytes(12)


def _unknown_datagram(uid: int, session_time: float, packet_id: int) -> bytes:
    return _header(packet_id, uid, session_time) + bytes(8)


def _udp_datagrams(recipe: dict[str, Any]) -> tuple[list[bytes], list[int]]:
    uid = int(recipe["session_uid"])
    track_id = int(recipe.get("track_id", 4))
    total = int(recipe.get("total_laps", 5))
    session_type = int(recipe.get("session_type", 15))
    packets: list[bytes] = []
    clock = 1.0
    packets.append(
        _session_datagram(uid, clock, track_id=track_id, total_laps=total, session_type=session_type)
    )
    if recipe.get("repeat_session_packet", True):
        clock += 1.0
        packets.append(
            _session_datagram(uid, clock, track_id=track_id, total_laps=total, session_type=session_type)
        )
    for lap in recipe.get("laps") or []:
        clock += 1.0
        packets.append(_lap_datagram(uid, clock, int(lap)))
    end = recipe.get("end_event")
    if isinstance(end, str) and len(end) == 4:
        clock += 1.0
        packets.append(_event_datagram(uid, clock, end.encode("ascii")))
    unknown: list[int] = []
    extra = recipe.get("unknown_packet_id")
    if isinstance(extra, int):
        clock += 1.0
        packets.append(_unknown_datagram(uid, clock, extra))
        if extra not in _KNOWN_PACKET_IDS:
            unknown.append(extra)
    return packets, unknown


def _wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def _run_udp(scenario: Scenario) -> dict[str, Any]:
    path = resolve_source(scenario.source_path)
    recipe = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(recipe, dict):
        raise ReplayContractError("UDP recipe must be a JSON object")
    if recipe.get("label") != "synthetic":
        raise ReplayContractError("reconstructed UDP recipe must be labelled synthetic")
    packets, unknown = _udp_datagrams(recipe)
    reset_lifecycle()
    state = TelemetryState()
    listener = UdpTelemetryListener(state, host="127.0.0.1", port=0, pg_sink=None, mysql_sink=None)
    latencies: list[float] = []
    transitions: list[dict[str, Any]] = []
    sent = 0
    try:
        listener.start()
        if not _wait_until(lambda: listener._socket is not None):
            raise ReplayContractError(f"UDP listener did not bind: {listener.get_status().get('bind_error')}")
        bound_host, bound_port = listener._socket.getsockname()[:2]
        assert_safe_target(str(bound_host), int(bound_port), allow_live_port=False)
        previous = get_lifecycle().view()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            for packet in packets:
                packet_id = packet[PACKET_ID_OFFSET] if len(packet) > PACKET_ID_OFFSET else None
                parsed_before = int(listener.get_status()["parsed_count"])
                started = time.perf_counter()
                sock.sendto(packet, ("127.0.0.1", int(bound_port)))
                sent += 1
                if packet_id in _KNOWN_PACKET_IDS:
                    _wait_until(
                        lambda target=parsed_before + 1: int(listener.get_status()["parsed_count"]) >= target
                    )
                else:
                    _wait_until(lambda sent=sent: int(listener.get_status()["packet_count"]) >= sent)
                latencies.append((time.perf_counter() - started) * 1000.0)
                view = state.get_latest().get("session_lifecycle") or {}
                phase = view.get("phase")
                count = view.get("session_count")
                if phase != previous.get("phase") or count != previous.get("session_count"):
                    live = view.get("live") if isinstance(view.get("live"), dict) else {}
                    transitions.append(
                        {
                            "kind": "lifecycle",
                            "from": previous.get("phase"),
                            "to": phase,
                            "created": isinstance(count, int)
                            and isinstance(previous.get("session_count"), int)
                            and count > previous.get("session_count"),
                            "session_count": count if isinstance(count, int) else 0,
                            "session_uid": live.get("session_uid"),
                            "reason": (view.get("last_transition") or {}).get("reason")
                            if isinstance(view.get("last_transition"), dict)
                            else None,
                            "operational_promoted": view.get("operational_promoted") is True,
                        }
                    )
                    previous = view
                elif sent == 2:
                    live = view.get("live") if isinstance(view.get("live"), dict) else {}
                    transitions.append(
                        {
                            "kind": "lifecycle",
                            "from": phase,
                            "to": phase,
                            "created": False,
                            "duplicate_packet": True,
                            "session_count": count if isinstance(count, int) else 0,
                            "session_uid": live.get("session_uid"),
                            "reason": "duplicate_session_packet",
                            "operational_promoted": False,
                        }
                    )
                progress = state.get_latest().get("cars_progress") or []
                for row in progress:
                    if isinstance(row, dict) and row.get("index") == 0 and row.get("current_lap_num"):
                        lap_number = int(row["current_lap_num"])
                        if not any(
                            item.get("kind") == "lap_progress" and item.get("lap") == lap_number
                            for item in transitions
                        ):
                            transitions.append({"kind": "lap_progress", "lap": lap_number})
        finally:
            sock.close()
    finally:
        listener.stop()
        reset_lifecycle()
    status = listener.get_status()
    parsed = int(status.get("parsed_count") or 0)
    transitions.append(
        {
            "kind": "source",
            "synthetic": True,
            "label": "synthetic",
            "fidelity": "reconstructed_udp",
            "notes": (
                "Datagrams were built at replay time from the production header and "
                "packet layouts and sent to 127.0.0.1. They are not a recorded session. "
                "Inter-arrival gaps were not reproduced; order was."
            ),
        }
    )
    transitions.append(
        {
            "kind": "skipped",
            "component": "engineer_completed_lap",
            "reason": _udp_engineer_skip_reason(),
        }
    )
    transitions.append(_voice_row())
    return {
        "packets_sent": sent,
        "packets_parsed": parsed,
        "unknown_packet_ids": unknown,
        "laps": [],
        "transitions": transitions,
        "radio": [],
        "talkback": [],
        "exceptions": [],
        "latencies": latencies,
        "backlog": 0,
        "exercised": ["socket", "parser", "udp_listener", "telemetry_state", "session_lifecycle"],
        "bypassed": ["engineer_completed_lap", "postgres", "elevenlabs", "system_tts", "phase8", "phase10"],
    }


def _skip_body(scenario: Scenario) -> dict[str, Any]:
    reason = str(scenario.expected.get("skip_reason") or "skipped")
    return {
        "packets_sent": 0,
        "packets_parsed": 0,
        "unknown_packet_ids": [],
        "laps": [],
        "transitions": [
            {"kind": "source", "synthetic": False, "label": "unavailable", "notes": reason},
            {"kind": "skipped", "reason": reason},
        ],
        "radio": [],
        "talkback": [],
        "exceptions": [],
        "latencies": [],
        "backlog": 0,
        "exercised": [],
        "bypassed": ["live_orchestrator", "socket", "parser", "postgres"],
    }


def _empty_body(exc: BaseException) -> dict[str, Any]:
    return {
        "packets_sent": 0,
        "packets_parsed": 0,
        "unknown_packet_ids": [],
        "laps": [],
        "transitions": [],
        "radio": [],
        "talkback": [],
        "exceptions": [_exception_row(exc, where="run_scenario")],
        "latencies": [],
        "backlog": 0,
        "exercised": [],
        "bypassed": [],
    }


REAL_ORIGINS = frozenset({"REAL_PROCESSED", "raw_udp"})
_DEFAULT_GAPS = {
    COVERAGE_SYNTHETIC: "synthetic data: generated or reconstructed, not recorded from the game",
    COVERAGE_PARTIAL: "derived from a real session but not its stored rows",
}
_PROCESSED_GAP = "processed: no socket, parser, listener or database writer"


def classify_coverage(scenario: Scenario) -> tuple[str, tuple[str, ...]]:
    """``real``, ``partial``, ``synthetic`` or ``none`` (a skip), and what is missing.

    Synthetic data is never real or partial. ``REAL_PROCESSED`` and a raw UDP
    capture are real. A derived fixture is partial. Anything else is partial
    with a gap that names its ``data_origin``. ``expected.coverage`` may only
    lower the class (real to partial), and ``expected.coverage_gaps`` adds the
    scenario's own gaps.
    """
    expected = scenario.expected
    gaps = [str(item) for item in (expected.get("coverage_gaps") or [])]
    if expected.get("skip_reason"):
        return COVERAGE_NONE, (f"skipped: {expected['skip_reason']}", *gaps)
    origin = str(expected.get("data_origin") or "")
    if scenario.synthetic:
        coverage = COVERAGE_SYNTHETIC
    elif scenario.fidelity is Fidelity.RAW_UDP or origin in REAL_ORIGINS:
        coverage = COVERAGE_REAL
    elif origin == "derived fixture":
        coverage = COVERAGE_PARTIAL
    else:
        coverage = COVERAGE_PARTIAL
        gaps.insert(0, f"data_origin {origin or 'unset'} is not labelled real")
    explicit = expected.get("coverage")
    if explicit is not None:
        if explicit not in COVERAGES:
            raise ReplayContractError("expected.coverage must be real, partial, synthetic or none")
        order = (COVERAGE_SYNTHETIC, COVERAGE_PARTIAL, COVERAGE_REAL)
        if explicit in order and order.index(explicit) > order.index(coverage):
            raise ReplayContractError(f"expected.coverage {explicit} is stronger than the data ({coverage})")
        coverage = explicit
    if not gaps and coverage in _DEFAULT_GAPS:
        gaps.append(_DEFAULT_GAPS[coverage])
    if scenario.fidelity is Fidelity.PROCESSED and _PROCESSED_GAP not in gaps:
        gaps.append(_PROCESSED_GAP)
    return coverage, tuple(gaps)


def _result_of(report: ReplayReport, skipped: bool) -> str:
    if skipped:
        return RESULT_SKIP
    if report.exceptions:
        return RESULT_FAIL
    if any(item.severity == SEVERITY_FAIL and not item.passed for item in report.assertions):
        return RESULT_FAIL
    return RESULT_PASS


def _assemble(scenario: Scenario, body: dict[str, Any], started_ns: int) -> ReplayReport:
    unknown = body.get("unknown_packet_ids") or []
    return ReplayReport(
        scenario_id=scenario.id,
        fidelity=scenario.fidelity,
        started_unix_ns=started_ns,
        duration_s=0.0,
        packets_sent=int(body.get("packets_sent") or 0),
        packets_parsed=int(body.get("packets_parsed") or 0),
        unknown_packet_ids=tuple(int(item) for item in unknown),
        laps_processed=tuple(body.get("laps") or ()),
        session_transitions=tuple(body.get("transitions") or ()),
        radio_events=tuple(body.get("radio") or ()),
        talkback=tuple(body.get("talkback") or ()),
        exceptions=tuple(body.get("exceptions") or ()),
        latency_ms=_latency(body.get("latencies") or []),
        queue_backlog_max=int(body.get("backlog") or 0),
        components_exercised=_uniq(body.get("exercised") or []),
        components_bypassed=_uniq(body.get("bypassed") or []),
        code_sha=None,
        data_synthetic=scenario.synthetic and scenario.fidelity is not Fidelity.RECONSTRUCTED_UDP,
    )


def _apply_assertions(report: ReplayReport, scenario: Scenario) -> tuple[tuple[AssertionResult, ...], tuple[dict[str, Any], ...]]:
    results: list[AssertionResult] = []
    extra: list[dict[str, Any]] = []
    for item in scenario.assertions:
        try:
            fn = get_assertion(item.name)
            results.append(fn(report, scenario, **dict(item.params)))
        except KeyError:
            extra.append(
                {
                    "kind": "exception",
                    "type": "KeyError",
                    "message": f"assertion {item.name} is not registered",
                    "where": "assertions",
                }
            )
            results.append(
                AssertionResult(
                    name=item.name,
                    passed=False,
                    detail=f"assertion {item.name} is not registered",
                    severity=SEVERITY_FAIL,
                )
            )
        except Exception as exc:
            extra.append(_exception_row(exc, where=item.name))
            results.append(
                AssertionResult(
                    name=item.name,
                    passed=False,
                    detail=f"{type(exc).__name__}: {exc}",
                    severity=SEVERITY_FAIL,
                )
            )
    return tuple(results), tuple(extra)


SPEED_UID = 880001
SPEED_HZ = 4
SPEED_SESSION_S = 180.0
FAST_SPEED_SESSION_S = 2.0


def write_speed_capture(
    path: str | os.PathLike[str],
    *,
    session_s: float = FAST_SPEED_SESSION_S,
    hz: int = SPEED_HZ,
    uid: int = SPEED_UID,
) -> Path:
    """Write a synthetic reconstructed capture paced by session time.

    The span is ``session_s`` seconds of game time at ``hz`` lap packets per
    second, plus one session packet and a SEND. It is not a recorded race.
    """
    if session_s <= 0 or hz < 1:
        raise ReplayContractError("speed capture needs a positive span and at least 1 Hz")
    destination = Path(path)
    step = 1.0 / float(hz)
    packets: list[tuple[float, bytes, int]] = []
    packets.append((0.0, _session_datagram(uid, 0.0, track_id=4, total_laps=66, session_type=15), PACKET_ID_SESSION))
    count = int(round(session_s * hz))
    for index in range(1, count + 1):
        moment = min(session_s, index * step)
        # Lap 1 covers the first 10 session seconds, then one new lap each 10 s.
        lap = int(moment // 10.0) + 1
        packets.append((moment, _lap_datagram(uid, moment, lap), PACKET_ID_LAP_DATA))
    packets.append((session_s, _event_datagram(uid, session_s, b"SEND"), PACKET_ID_EVENT))
    counts: dict[int, int] = {}
    for _moment, _payload, packet_id in packets:
        counts[packet_id] = counts.get(packet_id, 0) + 1
    metadata = CaptureMetadata(
        created_utc="2026-01-01T00:00:00Z",
        host="127.0.0.1",
        port=0,
        fidelity=Fidelity.RECONSTRUCTED_UDP,
        packet_format=2026,
        game_year=26,
        session_uids=(uid,),
        packet_id_counts=counts,
        record_count=len(packets),
        dropped_count=0,
        notes=(
            "synthetic reconstructed capture for speed measurement. "
            f"{session_s:g}s of session time at {hz} Hz. Not a recorded session."
        ),
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("wb") as handle:
        write_header(handle, metadata)
        origin = 1_700_000_000_000_000_000
        for moment, payload, _packet_id in packets:
            nanos = int(round(moment * 1_000_000_000))
            write_record(
                handle,
                CaptureRecord(
                    recv_unix_ns=origin + nanos,
                    recv_monotonic_ns=nanos,
                    source_host="127.0.0.1",
                    source_port=44000,
                    payload=payload,
                ),
            )
    return destination


def _listener_drops(sent: int, received: int) -> int:
    return max(0, int(sent) - int(received))


def _drain_listener(listener: UdpTelemetryListener, sent: int, timeout: float = 2.0) -> int:
    deadline = time.perf_counter() + timeout
    last = -1
    stable = 0
    while time.perf_counter() < deadline:
        count = int(listener.get_status()["packet_count"])
        if count >= sent:
            return count
        if count == last:
            stable += 1
            if stable >= 8:
                return count
        else:
            stable = 0
            last = count
        time.sleep(0.01)
    return int(listener.get_status()["packet_count"])


def run_udp_player(
    capture: str | os.PathLike[str],
    out_dir: str | os.PathLike[str],
    *,
    speed: float | str,
    pace: str = PACE_SESSION_TIME,
    scenario_id: str = "udp_speed",
) -> ReplayReport:
    """Play a capture with ``ReplayPlayer`` into a real listener. Sinks stay off.

    The player's own socket loop does the send. This function does not sleep
    between datagrams itself. Listener drops are ``sent - packet_count`` after
    the receive buffer has drained; the listener has no separate drop counter.
    """
    destination = Path(out_dir)
    destination.mkdir(parents=True, exist_ok=True)
    started_ns = time.time_ns()
    clock = time.perf_counter()
    reset_lifecycle()
    state = TelemetryState()
    listener = UdpTelemetryListener(state, host="127.0.0.1", port=0, pg_sink=None, mysql_sink=None)
    summary: dict[str, Any] = {}
    receive_buffer = 0
    try:
        listener.start()
        if not _wait_until(lambda: listener._socket is not None):
            raise ReplayContractError(f"UDP listener did not bind: {listener.get_status().get('bind_error')}")
        bound_host, bound_port = listener._socket.getsockname()[:2]
        assert_safe_target(str(bound_host), int(bound_port), allow_live_port=False)
        receive_buffer = int(listener._socket.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF))
        player = ReplayPlayer(
            capture,
            host="127.0.0.1",
            port=int(bound_port),
            speed=speed,
            pace=pace,
            allow_live_port=False,
        )
        summary = player.run()
        received = _drain_listener(listener, int(summary.get("sent") or 0))
    finally:
        listener.stop()
    status = listener.get_status()
    parsed = int(status.get("parsed_count") or 0)
    latest = state.get_latest()
    view = latest.get("session_lifecycle") if isinstance(latest.get("session_lifecycle"), dict) else {}
    live = view.get("live") if isinstance(view.get("live"), dict) else {}
    progress = latest.get("cars_progress") if isinstance(latest.get("cars_progress"), list) else []
    final_lap = None
    for row in progress:
        if isinstance(row, dict) and row.get("current_lap_num"):
            final_lap = int(row["current_lap_num"])
    recent = latest.get("events_recent") if isinstance(latest.get("events_recent"), list) else []
    event_types = [
        str(item.get("event_type"))
        for item in recent
        if isinstance(item, dict) and item.get("event_type")
    ]
    sent = int(summary.get("sent") or 0)
    drops = _listener_drops(sent, int(status.get("packet_count") or 0))
    requested = summary.get("requested_speed", speed)
    effective = summary.get("effective_speed")
    transitions = [
        {
            "kind": "source",
            "synthetic": True,
            "label": "synthetic",
            "fidelity": Fidelity.RECONSTRUCTED_UDP.value,
            "notes": (
                "Played through ReplayPlayer into UdpTelemetryListener. "
                "Sinks off. Not a recorded session."
            ),
        },
        {
            "kind": "lifecycle",
            "from": None,
            "to": view.get("phase"),
            "created": int(view.get("session_count") or 0) == 1,
            "session_count": int(view.get("session_count") or 0),
            "session_uid": live.get("session_uid"),
            "reason": "final",
            "operational_promoted": view.get("operational_promoted") is True,
        },
        {"kind": "lap_progress", "lap": final_lap},
        {"kind": "events", "types": event_types},
        {
            "kind": "speed",
            "requested_speed": requested if isinstance(requested, (int, float, str)) else str(speed),
            "effective_speed": effective,
            "speed_shortfall": summary.get("speed_shortfall") is True,
            "speed_note": summary.get("speed_note"),
            "pace": pace,
            "player_sent": sent,
            "listener_packets": int(status.get("packet_count") or 0),
            "listener_parsed": parsed,
            "drops": drops,
            "receive_buffer_bytes": receive_buffer,
            "player": "ReplayPlayer",
        },
        {
            "kind": "skipped",
            "component": "engineer_completed_lap",
            "reason": _udp_engineer_skip_reason(),
        },
    ]
    reset_lifecycle()
    report = ReplayReport(
        scenario_id=scenario_id,
        fidelity=Fidelity.RECONSTRUCTED_UDP,
        started_unix_ns=started_ns,
        duration_s=round(max(0.0, time.perf_counter() - clock), 6),
        packets_sent=sent,
        packets_parsed=parsed,
        unknown_packet_ids=(),
        session_transitions=tuple(transitions),
        exceptions=(),
        latency_ms=_latency([]),
        queue_backlog_max=0,
        components_exercised=_uniq(("socket", "parser", "udp_listener", "telemetry_state", "session_lifecycle", "replay_player")),
        components_bypassed=_uniq(("engineer_completed_lap", "postgres", "elevenlabs", "system_tts")),
        code_sha=_code_sha(),
    )
    (destination / REPORT_FILENAME).write_text(report.to_json(), encoding="utf-8")
    return report


def run_scenario(
    scenario: Scenario,
    out_dir: str | os.PathLike[str],
    *,
    replay_speed: float | None = None,
) -> ReplayReport:
    """Run one scenario and write ``out_dir / report.json``."""
    if not isinstance(scenario, Scenario):
        raise ReplayContractError("scenario must be a Scenario")
    destination = Path(out_dir)
    destination.mkdir(parents=True, exist_ok=True)
    started_ns = time.time_ns()
    clock = time.perf_counter()
    caught = _ErrorLog()
    loggers = [
        logging.getLogger("telemetry.live_race_engineer"),
        logging.getLogger("telemetry.radio_orchestrator"),
        logging.getLogger("telemetry.udp"),
        logging.getLogger("telemetry.strategy_sim"),
    ]
    for logger in loggers:
        logger.addHandler(caught)
    body: dict[str, Any]
    skipped = bool(scenario.expected.get("skip_reason"))
    coverage, coverage_gaps = classify_coverage(scenario)
    try:
        if skipped:
            body = _skip_body(scenario)
        elif scenario.fidelity is Fidelity.PROCESSED:
            sandbox = destination / "_sandbox"
            _prepare_radio_sandbox(sandbox)
            session_clock = None
            if replay_speed is not None:
                session_clock = _SessionClock(ReplayClock(), float(replay_speed))
            with _radio_sandbox(sandbox) as holder:
                body = _run_processed(scenario, holder, session_clock=session_clock)
        elif scenario.fidelity in (Fidelity.RAW_UDP, Fidelity.RECONSTRUCTED_UDP):
            body = _run_udp(scenario)
        else:
            raise ReplayContractError(f"unsupported fidelity {scenario.fidelity}")
    except Exception as exc:
        body = _empty_body(exc)
    finally:
        for logger in loggers:
            logger.removeHandler(caught)
    # Only real failures go in exceptions. The CLI treats any exception row as
    # a failed scenario. A handled gap and a skip stay on the timeline.
    failures = list(body.get("exceptions") or [])
    notes: list[dict[str, Any]] = []
    for row in caught.rows:
        if row.get("kind", "exception") == "exception":
            failures.append(row)
        else:
            notes.append(row)
    body["exceptions"] = failures
    if notes:
        body["transitions"] = list(body.get("transitions") or []) + notes
    report = _assemble(scenario, body, started_ns)
    results, extra = _apply_assertions(report, scenario)
    if extra:
        report = replace(report, exceptions=tuple(report.exceptions) + extra)
        results, extra_again = _apply_assertions(report, scenario)
        if extra_again:
            report = replace(report, exceptions=tuple(report.exceptions) + extra_again)
    duration = max(0.0, time.perf_counter() - clock)
    report = replace(
        report,
        assertions=results,
        duration_s=round(duration, 6),
        code_sha=_code_sha(),
        coverage=coverage,
        coverage_gaps=coverage_gaps,
    )
    report = replace(report, result=_result_of(report, skipped))
    (destination / REPORT_FILENAME).write_text(report.to_json(), encoding="utf-8")
    return report


def run_all(
    scenario_dir: str | os.PathLike[str],
    out_dir: str | os.PathLike[str],
    tags: Sequence[str] | None = None,
) -> list[ReplayReport]:
    """Load every ``*.json`` directly inside ``scenario_dir`` and run the selected ones."""
    folder = Path(scenario_dir)
    paths = sorted(path for path in folder.glob("*.json") if path.is_file())
    scenarios = [Scenario.load(path) for path in paths]
    if tags is not None:
        wanted = set(tags)
        scenarios = [scenario for scenario in scenarios if any(tag in wanted for tag in scenario.tags)]
    scenarios.sort(key=lambda scenario: scenario.id)
    destination = Path(out_dir)
    reports: list[ReplayReport] = []
    for scenario in scenarios:
        reports.append(run_scenario(scenario, destination / scenario.id))
    return reports


def compare(
    baseline_report: ReplayReport,
    new_report: ReplayReport,
    expectations: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Diff two reports and return the ``compare_result`` document."""
    return report_mod.compare(baseline_report, new_report, expectations)
