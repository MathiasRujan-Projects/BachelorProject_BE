"""Send a ``.f1udp`` capture to a UDP port, in record order, at a chosen pace.

The player reads ``contract.read_header`` / ``contract.iter_records`` and
sends each payload with ``socket.sendto``. Payload bytes are not rewritten.
``contract.assert_safe_target`` runs before any send. Port 20777 is the live
game port; sending there requires ``allow_live_port`` because a running game
may already be bound to it.

Pacing uses an injectable clock and sleep so tests do not wait on wall time.
``pause``, ``resume``, ``stop`` and ``restart`` are safe to call from another
thread. A short or truncated record is skipped, counted, and does not stop
the rest of the capture.
"""
from __future__ import annotations

import math
import socket
import struct
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from telemetry.parser import (
    HEADER_FORMAT,
    LAYOUT_2025,
    LAYOUT_2026,
    PACKET_FORMAT_2026,
    PACKET_HEADER_SIZE,
    PACKET_ID_LAP_DATA,
    parse_f1_packet,
)
from telemetry.replay.contract import (
    LIVE_UDP_PORT,
    PACE_AS_RECEIVED,
    PACE_FLAT,
    PACE_SESSION_TIME,
    PACES,
    CaptureRecord,
    ReplayContractError,
    ReplaySafetyError,
    assert_safe_target,
    iter_records,
    read_header,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = LIVE_UDP_PORT

# Float noise only. A real send-loop overrun is much larger than this.
_SPEED_ABS_TOL = 1e-6
_SPEED_REL_TOL = 1e-6

Clock = Callable[[], float]
Sleeper = Callable[[float], None]
ProgressCallback = Callable[["ReplayProgress"], None]


@dataclass(frozen=True)
class ReplayProgress:
    """One progress sample. ``elapsed_s`` excludes time spent paused."""

    sent: int
    total: int
    elapsed_s: float
    session_time: float | None
    lap: int | None
    session_uid: int | None
    repeat_index: int
    repeats: int
    paused: bool


def parse_speed(value: float | str) -> float | str:
    """Accept a positive finite speed or ``max`` (no sleep)."""
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "max":
            return "max"
        try:
            value = float(text)
        except ValueError as exc:
            raise ValueError("speed must be a positive number or 'max'") from exc
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("speed must be a positive number or 'max'")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("speed must be a positive number or 'max'")
    return number


def format_progress(progress: ReplayProgress) -> str:
    lap = "-" if progress.lap is None else str(progress.lap)
    uid = "-" if progress.session_uid is None else str(progress.session_uid)
    session = "-" if progress.session_time is None else f"{progress.session_time:.3f}"
    return (
        f"replay {progress.sent}/{progress.total} "
        f"elapsed={progress.elapsed_s:.3f}s "
        f"session_time={session}s lap={lap} session_uid={uid} "
        f"pass={progress.repeat_index + 1}/{progress.repeats}"
    )


def format_summary(summary: dict[str, Any]) -> str:
    effective = summary.get("effective_speed")
    effective_text = "-" if effective is None else f"{effective:.6f}"
    return (
        f"sent={summary['sent']} skipped={summary['skipped']} "
        f"malformed={summary['malformed']} uid_changes={summary['uid_changes']} "
        f"duration_s={summary['duration_s']:.6f} "
        f"requested_speed={summary['requested_speed']} "
        f"effective_speed={effective_text} "
        f"{summary['speed_note']}"
    )


def _header_fields(payload: bytes) -> tuple[Any, ...] | None:
    """Unpack ``HEADER_FORMAT`` only. This does not call the full parser."""
    if len(payload) < PACKET_HEADER_SIZE:
        return None
    try:
        return struct.unpack_from(HEADER_FORMAT, payload, 0)
    except struct.error:
        return None


def _session_time(fields: tuple[Any, ...]) -> float | None:
    """``m_sessionTime`` is the float in the header (``HEADER_FORMAT`` index 7)."""
    try:
        value = float(fields[7])
    except (TypeError, ValueError, IndexError):
        return None
    if not math.isfinite(value):
        return None
    return value


def _session_uid(fields: tuple[Any, ...]) -> int | None:
    try:
        return int(fields[6])
    except (TypeError, ValueError, IndexError):
        return None


def _player_lap(payload: bytes, fields: tuple[Any, ...]) -> int | None:
    """Lap of the player car on a lap-data packet, via the production parser.

    The parser owns the lap-data layout. Other packet ids are not parsed.
    """
    try:
        packet_id = int(fields[5])
    except (TypeError, ValueError, IndexError):
        return None
    if packet_id != PACKET_ID_LAP_DATA:
        return None
    # Confirm the player slot exists before calling the parser. The size comes
    # from the production layouts, not a copied struct definition.
    try:
        packet_format = int(fields[0])
        player = int(fields[10])
    except (TypeError, ValueError, IndexError):
        return None
    layout = LAYOUT_2026 if packet_format >= PACKET_FORMAT_2026 else LAYOUT_2025
    if player < 0 or player >= layout.max_cars:
        return None
    need = PACKET_HEADER_SIZE + (player + 1) * layout.lap_data_size
    if len(payload) < need:
        return None
    parsed = parse_f1_packet(payload)
    if not isinstance(parsed, dict):
        return None
    lap = parsed.get("lap")
    if not isinstance(lap, dict):
        return None
    current = lap.get("current_lap_num")
    if isinstance(current, bool) or not isinstance(current, int):
        return None
    return current


class ReplayPlayer:
    """Replay one capture to ``host:port``.

    ``clock`` returns seconds. ``sleep`` receives a non-negative duration.
    ``pause_poll_s`` is the longest sleep slice, so a controlling thread can
    pause during a gap. Tests that assert exact gap sleeps set this larger
    than any gap.
    """

    def __init__(
        self,
        path: str | Path,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        *,
        allow_live_port: bool = False,
        allow_remote: bool = False,
        speed: float | str = 1.0,
        pace: str = PACE_AS_RECEIVED,
        repeat: int = 1,
        clock: Clock | None = None,
        sleep: Sleeper | None = None,
        on_progress: ProgressCallback | None = None,
        pause_poll_s: float = 0.05,
        udp_socket: socket.socket | None = None,
    ) -> None:
        if pace not in PACES:
            raise ValueError("pace must be session_time, as_received, or flat")
        if isinstance(repeat, bool) or not isinstance(repeat, int) or repeat < 1:
            raise ValueError("repeat must be an integer >= 1")
        if not math.isfinite(pause_poll_s) or pause_poll_s <= 0:
            raise ValueError("pause_poll_s must be a positive finite number")
        self.path = Path(path)
        self.host = host
        self.port = port
        self.allow_live_port = allow_live_port
        self.allow_remote = allow_remote
        self.speed = parse_speed(speed)
        self.pace = pace
        self.repeat = repeat
        self._clock = clock or _monotonic
        self._sleep = sleep or _wall_sleep
        self._on_progress = on_progress
        self._pause_poll_s = float(pause_poll_s)
        self._udp_socket = udp_socket
        self._paused = threading.Event()
        self._stop = threading.Event()
        self._restart = threading.Event()
        self._done = threading.Event()
        self._run_lock = threading.Lock()
        self._paused_s = 0.0
        self._origin = 0.0
        self.summary: dict[str, Any] | None = None

    @property
    def is_paused(self) -> bool:
        return self._paused.is_set()

    @property
    def is_stopped(self) -> bool:
        return self._stop.is_set()

    @property
    def done(self) -> threading.Event:
        return self._done

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    def stop(self) -> None:
        self._stop.set()
        self._paused.clear()

    def restart(self) -> None:
        """Play the capture again from the first record, including repeats."""
        self._restart.set()
        self._paused.clear()

    def run(self) -> dict[str, Any]:
        """Send the capture. Returns the summary dict, including on Ctrl-C.

        ``KeyboardInterrupt`` is consumed. The summary sets ``interrupted``.
        A live-port or remote-host refusal raises ``ReplaySafetyError`` before
        a socket send and before the file is required to exist.
        """
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("replay is already running")
        self._done.clear()
        self._stop.clear()
        self._restart.clear()
        self._paused.clear()
        self._live: dict[str, Any] = {
            "sent": 0,
            "skipped": 0,
            "malformed": 0,
            "content_s": 0.0,
            "flat_intervals": 0,
            "fallbacks": 0,
            "passes_completed": 0,
            "last_uid": None,
            "last_session": None,
            "last_lap": None,
            "transitions": [],
            "stopped": False,
            "interrupted": False,
        }
        owned_socket: socket.socket | None = None
        try:
            self._check_target()
            self._origin = self._clock()
            records, file_malformed = self._load_records()
            self._live["malformed"] = int(self._live["malformed"]) + file_malformed
            self._live["skipped"] = int(self._live["skipped"]) + file_malformed
            sendable = sum(1 for record in records if _header_fields(record.payload) is not None)
            total = sendable * self.repeat
            sock = self._udp_socket
            if sock is None:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                owned_socket = sock
            destination = (self._send_host(), self.port)
            self._paused_s = 0.0
            pass_index = 0
            while pass_index < self.repeat:
                if self._stop.is_set():
                    self._live["stopped"] = True
                    break
                outcome = self._play_pass(
                    records,
                    sock,
                    destination,
                    pass_index=pass_index,
                    total=total,
                )
                if outcome == "restart":
                    self._restart.clear()
                    pass_index = 0
                    self._live["passes_completed"] = 0
                    continue
                if outcome == "stop":
                    self._live["stopped"] = True
                    break
                self._live["passes_completed"] = int(self._live["passes_completed"]) + 1
                pass_index += 1
        except KeyboardInterrupt:
            self._live["interrupted"] = True
            self._live["stopped"] = True
            self._stop.set()
        finally:
            if owned_socket is not None:
                try:
                    owned_socket.close()
                except OSError:
                    pass
            self._done.set()
            self._run_lock.release()
        duration = max(0.0, self._clock() - self._origin - self._paused_s)
        speed_report = _speed_report(
            requested=self.speed,
            pace=self.pace,
            content_s=float(self._live["content_s"]),
            flat_intervals=int(self._live["flat_intervals"]),
            duration_s=duration,
            sent=int(self._live["sent"]),
        )
        transitions = list(self._live["transitions"])
        summary = {
            "sent": int(self._live["sent"]),
            "skipped": int(self._live["skipped"]),
            "malformed": int(self._live["malformed"]),
            "uid_changes": len(transitions),
            "uid_transitions": transitions,
            "duration_s": duration,
            "requested_speed": speed_report["requested_speed"],
            "effective_speed": speed_report["effective_speed"],
            "speed_shortfall": speed_report["speed_shortfall"],
            "speed_note": speed_report["speed_note"],
            "pace": self.pace,
            "repeats_requested": self.repeat,
            "passes_completed": int(self._live["passes_completed"]),
            "interrupted": bool(self._live["interrupted"]),
            "stopped": bool(self._live["stopped"]),
            "last_lap": self._live["last_lap"],
            "last_session_time": self._live["last_session"],
            "last_session_uid": self._live["last_uid"],
            "session_time_fallbacks": int(self._live["fallbacks"]),
        }
        self.summary = summary
        return summary

    def _check_target(self) -> None:
        try:
            assert_safe_target(
                self.host,
                self.port,
                self.allow_live_port,
                allow_remote=self.allow_remote,
            )
        except ReplaySafetyError as exc:
            if self.port == LIVE_UDP_PORT and not self.allow_live_port:
                raise ReplaySafetyError(
                    f"{exc}. A running game may be using port {LIVE_UDP_PORT}; "
                    "pass allow_live_port (CLI: --allow-live-port) to override."
                ) from exc
            raise

    def _send_host(self) -> str:
        if self.host.strip().lower() == "localhost":
            return "127.0.0.1"
        return self.host

    def _load_records(self) -> tuple[list[CaptureRecord], int]:
        records: list[CaptureRecord] = []
        malformed = 0
        with self.path.open("rb") as handle:
            read_header(handle)
            try:
                for record in iter_records(handle):
                    records.append(record)
            except ReplayContractError:
                # The stream cannot be resynced after a truncated record.
                # Keep the records already read and count the broken tail.
                malformed += 1
        return records, malformed

    def _play_pass(
        self,
        records: list[CaptureRecord],
        sock: socket.socket,
        destination: tuple[str, int],
        *,
        pass_index: int,
        total: int,
    ) -> str:
        """Send one pass. Counters on ``self._live`` update before each return path.

        A ``KeyboardInterrupt`` during the pass leaves those counters current and
        propagates, so ``run`` can still return a summary.
        """
        live = self._live
        prev_mono: int | None = None
        prev_session: float | None = None
        status = "ok"
        for index, record in enumerate(records):
            status = self._wait_ready()
            if status != "ok":
                break
            fields = _header_fields(record.payload)
            if fields is None:
                live["malformed"] = int(live["malformed"]) + 1
                live["skipped"] = int(live["skipped"]) + 1
                continue
            unscaled, delay, fallback = self._gap(record, fields, prev_mono, prev_session)
            if fallback:
                live["fallbacks"] = int(live["fallbacks"]) + 1
            if delay > 0:
                slept, status = self._sleep_for(delay)
                if status == "ok":
                    live["content_s"] = float(live["content_s"]) + unscaled
                    if self.pace == PACE_FLAT:
                        live["flat_intervals"] = int(live["flat_intervals"]) + 1
                elif slept > 0:
                    live["content_s"] = float(live["content_s"]) + unscaled * min(1.0, slept / delay)
                    if self.pace == PACE_FLAT:
                        live["flat_intervals"] = int(live["flat_intervals"]) + 1
                if status != "ok":
                    break
            sock.sendto(record.payload, destination)
            live["sent"] = int(live["sent"]) + 1
            session_time = _session_time(fields)
            uid = _session_uid(fields)
            lap = _player_lap(record.payload, fields)
            if lap is not None:
                live["last_lap"] = lap
            last_uid = live["last_uid"]
            if uid is not None and last_uid is not None and uid != last_uid:
                live["transitions"].append(
                    {
                        "record_index": index,
                        "repeat_index": pass_index,
                        "from_uid": last_uid,
                        "to_uid": uid,
                        "session_time": session_time,
                    }
                )
            if uid is not None:
                live["last_uid"] = uid
            if session_time is not None:
                live["last_session"] = session_time
            prev_mono = record.recv_monotonic_ns
            prev_session = session_time
            self._emit(
                sent=int(live["sent"]),
                total=total,
                session_time=live["last_session"],
                lap=live["last_lap"],
                session_uid=live["last_uid"],
                repeat_index=pass_index,
            )
        else:
            status = "ok"
        return status

    def _gap(
        self,
        record: CaptureRecord,
        fields: tuple[Any, ...],
        prev_mono: int | None,
        prev_session: float | None,
    ) -> tuple[float, float, bool]:
        """Return ``(unscaled_content, sleep_seconds, fell_back_to_receive_clock)``."""
        if self.pace == PACE_FLAT:
            if prev_mono is None and prev_session is None:
                return 0.0, 0.0, False
            delay = 0.0 if self.speed == "max" else 1.0 / float(self.speed)
            return 1.0, delay, False
        if prev_mono is None:
            return 0.0, 0.0, False
        received = _received_gap(prev_mono, record.recv_monotonic_ns)
        if self.pace == PACE_AS_RECEIVED:
            return received, _scaled(received, self.speed), False
        current = _session_time(fields)
        if prev_session is None or current is None:
            return received, _scaled(received, self.speed), True
        delta = current - prev_session
        if delta < 0:
            return received, _scaled(received, self.speed), True
        return delta, _scaled(delta, self.speed), False

    def _sleep_for(self, delay: float) -> tuple[float, str]:
        remaining = delay
        slept = 0.0
        while remaining > 0:
            status = self._wait_ready()
            if status != "ok":
                return slept, status
            chunk = remaining if remaining <= self._pause_poll_s else self._pause_poll_s
            before = self._clock()
            self._sleep(chunk)
            slept += max(0.0, self._clock() - before)
            remaining -= chunk
        status = self._wait_ready()
        return slept, status

    def _wait_ready(self) -> str:
        while True:
            if self._stop.is_set():
                return "stop"
            if self._restart.is_set():
                return "restart"
            if not self._paused.is_set():
                return "ok"
            before = self._clock()
            self._sleep(self._pause_poll_s)
            self._paused_s += max(0.0, self._clock() - before)

    def _emit(
        self,
        *,
        sent: int,
        total: int,
        session_time: float | None,
        lap: int | None,
        session_uid: int | None,
        repeat_index: int,
    ) -> None:
        if self._on_progress is None:
            return
        elapsed = max(0.0, self._clock() - self._origin - self._paused_s)
        self._on_progress(
            ReplayProgress(
                sent=sent,
                total=total,
                elapsed_s=elapsed,
                session_time=session_time,
                lap=lap,
                session_uid=session_uid,
                repeat_index=repeat_index,
                repeats=self.repeat,
                paused=self._paused.is_set(),
            )
        )


def _received_gap(previous_ns: int, current_ns: int) -> float:
    delta = current_ns - previous_ns
    if delta <= 0:
        return 0.0
    return delta / 1_000_000_000

def _scaled(gap: float, speed: float | str) -> float:
    if speed == "max" or gap <= 0:
        return 0.0
    return gap / float(speed)


def _speed_report(
    *,
    requested: float | str,
    pace: str,
    content_s: float,
    flat_intervals: int,
    duration_s: float,
    sent: int,
) -> dict[str, Any]:
    if requested == "max":
        effective = (sent / duration_s) if duration_s > 0 and sent else None
        return {
            "requested_speed": "max",
            "effective_speed": effective,
            "speed_shortfall": False,
            "speed_note": (
                "requested max (no sleep); effective_speed is packets per second "
                "when the clock moved. A shortfall is not applicable."
            ),
        }
    requested_f = float(requested)
    if pace == PACE_FLAT:
        if flat_intervals <= 0 or duration_s <= 0:
            effective = requested_f
        else:
            effective = flat_intervals / duration_s
        unit = "packets/s"
    else:
        if content_s <= 0 or duration_s <= 0:
            effective = requested_f
        else:
            effective = content_s / duration_s
        unit = "x"
    tolerance = max(_SPEED_ABS_TOL, requested_f * _SPEED_REL_TOL)
    shortfall = effective + tolerance < requested_f
    if shortfall:
        note = (
            f"sender overloaded: effective {effective:.6f} {unit} is below "
            f"requested {requested_f:g} {unit}. This is a throughput shortfall, "
            "not a packet-format failure."
        )
    else:
        note = f"effective {effective:.6f} {unit} vs requested {requested_f:g} {unit}"
    return {
        "requested_speed": requested_f,
        "effective_speed": effective,
        "speed_shortfall": shortfall,
        "speed_note": note,
    }


def _monotonic() -> float:
    import time

    return time.monotonic()


def _wall_sleep(seconds: float) -> None:
    import time

    if seconds > 0:
        time.sleep(seconds)
