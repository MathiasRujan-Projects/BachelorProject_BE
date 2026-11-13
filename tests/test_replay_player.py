"""Replay player, pacing, and the synthetic UDP reconstruct adapter."""
from __future__ import annotations

import io
import json
import os
import socket
import struct
import sys
import threading
import time
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.parser import HEADER_FORMAT, parse_f1_packet  # noqa: E402
from telemetry.replay.contract import (  # noqa: E402
    LIVE_UDP_PORT,
    CaptureMetadata,
    CaptureRecord,
    Fidelity,
    ReplaySafetyError,
    iter_records,
    read_header,
    write_header,
    write_record,
)
from telemetry.replay.player import ReplayPlayer, format_summary  # noqa: E402
from telemetry.replay.export_db import ExportError  # noqa: E402
from telemetry.replay.reconstruct import (  # noqa: E402
    OMITTED_PACKET_FAMILIES,
    ReconstructError,
    adapt_export_records,
    reconstruct_capture,
)
from telemetry.session_lifecycle import reset_lifecycle  # noqa: E402
from telemetry.state import TelemetryState  # noqa: E402
from telemetry.udp_listener import UdpTelemetryListener  # noqa: E402

UID = 424242
UID_B = 999001
PLAYER = 5


class Clock:
    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


class SlowClock(Clock):
    """Each sleep costs four times the requested gap. The sender is overloaded."""

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds * 4


class Gate:
    """Blocks each sleep until ``release`` so another thread can pause the player."""

    def __init__(self) -> None:
        self.calls: list[float] = []
        self.t = 0.0
        self._cv = threading.Condition()
        self._entered = 0
        self._released = 0

    def clock(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.calls.append(float(seconds))
        self.t += float(seconds)
        with self._cv:
            self._entered += 1
            ticket = self._entered
            self._cv.notify_all()
            while self._released < ticket:
                self._cv.wait()

    def wait_entered(self, count: int, timeout: float = 2.0) -> None:
        with self._cv:
            end = time.monotonic() + timeout
            while self._entered < count:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise AssertionError(f"sleep entered {self._entered}, want {count}")
                self._cv.wait(timeout=remaining)

    def release(self) -> None:
        with self._cv:
            self._released += 1
            self._cv.notify_all()


class FakeSock:
    def __init__(self) -> None:
        self.sent: list[tuple[bytes, tuple[str, int]]] = []

    def sendto(self, payload: bytes, address: tuple[str, int]) -> int:
        self.sent.append((bytes(payload), address))
        return len(payload)

    def close(self) -> None:
        return None


def _payload(packet_id: int, uid: int, session_time: float, tail: bytes = b"") -> bytes:
    header = struct.pack(
        HEADER_FORMAT, 2026, 26, 0, 0, 0, packet_id, uid, session_time, 0, 0, 0, 0
    )
    return header + tail


def _record(payload: bytes, mono_ns: int, unix_ns: int = 0) -> CaptureRecord:
    return CaptureRecord(unix_ns, mono_ns, "127.0.0.1", 1, payload)


def _write(path: Path, records: list[CaptureRecord], *, notes: str = "synthetic test data, not a live capture") -> None:
    counts: dict[int, int] = {}
    uids: list[int] = []
    packet_format = None
    game_year = None
    for record in records:
        if len(record.payload) < 29:
            continue
        header = struct.unpack_from(HEADER_FORMAT, record.payload, 0)
        packet_format = int(header[0]) if packet_format is None else packet_format
        game_year = int(header[1]) if game_year is None else game_year
        packet_id = int(header[5])
        counts[packet_id] = counts.get(packet_id, 0) + 1
        uid = int(header[6])
        if uid not in uids:
            uids.append(uid)
    metadata = CaptureMetadata(
        created_utc="2026-11-13T20:45:00Z",
        host="127.0.0.1",
        port=20778,
        fidelity=Fidelity.RECONSTRUCTED_UDP,
        packet_format=packet_format,
        game_year=game_year,
        session_uids=tuple(uids),
        packet_id_counts=counts,
        record_count=len(records),
        notes=notes,
    )
    with path.open("wb") as handle:
        write_header(handle, metadata)
        for record in records:
            write_record(handle, record)


def _player(path: Path, clock: Clock, **kwargs: object) -> tuple[ReplayPlayer, FakeSock]:
    sock = FakeSock()
    player = ReplayPlayer(
        path,
        host="127.0.0.1",
        port=19999,
        speed=kwargs.get("speed", 1),  # type: ignore[arg-type]
        pace=kwargs.get("pace", "as_received"),  # type: ignore[arg-type]
        repeat=kwargs.get("repeat", 1),  # type: ignore[arg-type]
        clock=clock.clock,
        sleep=clock.sleep,
        pause_poll_s=float(kwargs.get("pause_poll_s", 1e9)),  # type: ignore[arg-type]
        udp_socket=sock,  # type: ignore[arg-type]
        on_progress=kwargs.get("on_progress"),  # type: ignore[arg-type]
        allow_live_port=bool(kwargs.get("allow_live_port", False)),
        allow_remote=bool(kwargs.get("allow_remote", False)),
    )
    return player, sock


class PacingTests(unittest.TestCase):
    def test_as_received_speeds_and_max(self) -> None:
        payloads = [
            _payload(1, UID, 0.0, b"A"),
            _payload(2, UID, 0.0, b"B"),
        ]
        records = [_record(payloads[0], 0), _record(payloads[1], 1_000_000_000)]
        with self.subTest(speed=1):
            self._assert_sleeps(records, speed=1, expected=[1.0])
        with self.subTest(speed=2):
            self._assert_sleeps(records, speed=2, expected=[0.5])
        with self.subTest(speed=5):
            self._assert_sleeps(records, speed=5, expected=[0.2])
        with self.subTest(speed=10):
            self._assert_sleeps(records, speed=10, expected=[0.1])
        with self.subTest(speed="max"):
            summary, sock, clock = self._run(records, speed="max")
            self.assertEqual(clock.sleeps, [])
            self.assertFalse(summary["speed_shortfall"])
            self.assertEqual(summary["requested_speed"], "max")
            self.assertEqual([item[0] for item in sock.sent], payloads)

    def test_session_time_pace_ignores_receive_gaps(self) -> None:
        records = [
            _record(_payload(1, UID, 10.0), 0),
            _record(_payload(2, UID, 14.0), 100_000_000_000),
        ]
        summary, sock, clock = self._run(records, speed=2, pace="session_time")
        self.assertEqual(clock.sleeps, [2.0])
        self.assertEqual(summary["session_time_fallbacks"], 0)
        self.assertAlmostEqual(summary["effective_speed"], 2.0)
        self.assertFalse(summary["speed_shortfall"])
        self.assertEqual(len(sock.sent), 2)

    def test_session_time_falls_back_when_the_header_time_is_unusable(self) -> None:
        nan = float("nan")
        records = [
            _record(_payload(1, UID, 10.0), 0),
            _record(_payload(1, UID, nan), 2_000_000_000),
            _record(_payload(1, UID, 20.0), 6_000_000_000),
        ]
        summary, _sock, clock = self._run(records, speed=1, pace="session_time")
        self.assertEqual(clock.sleeps, [2.0, 4.0])
        self.assertEqual(summary["session_time_fallbacks"], 2)

    def test_backwards_session_time_uses_the_receive_clock(self) -> None:
        records = [
            _record(_payload(1, UID, 10.0), 0),
            _record(_payload(1, UID, 8.0), 1_000_000_000),
        ]
        summary, _sock, clock = self._run(records, speed=1, pace="session_time")
        self.assertEqual(clock.sleeps, [1.0])
        self.assertEqual(summary["session_time_fallbacks"], 1)

    def test_flat_rate_is_packets_per_second(self) -> None:
        records = [_record(_payload(1, UID, float(index)), index * 1_000_000_000) for index in range(3)]
        summary, sock, clock = self._run(records, speed=10, pace="flat")
        self.assertEqual(len(sock.sent), 3)
        self.assertEqual(len(clock.sleeps), 2)
        for slept in clock.sleeps:
            self.assertAlmostEqual(slept, 0.1)
        self.assertAlmostEqual(summary["effective_speed"], 10.0, places=6)
        self.assertFalse(summary["speed_shortfall"])

    def test_overload_is_reported_separately_from_a_bad_packet(self) -> None:
        records = [
            _record(_payload(1, UID, 0.0), 0),
            _record(_payload(2, UID, 1.0), 1_000_000_000),
        ]
        folder = Path(self._tmp())
        path = folder / "capture.f1udp"
        _write(path, records)
        clock = SlowClock()
        player, sock = _player(path, clock, speed=2, pace="as_received")
        summary = player.run()
        self.assertEqual(len(sock.sent), 2)
        self.assertTrue(summary["speed_shortfall"])
        self.assertAlmostEqual(summary["effective_speed"], 0.5)
        self.assertIn("overloaded", summary["speed_note"])
        self.assertIn("overloaded", format_summary(summary))
        self.assertEqual(summary["malformed"], 0)

    def _assert_sleeps(self, records: list[CaptureRecord], *, speed: float, expected: list[float]) -> None:
        summary, _sock, clock = self._run(records, speed=speed, pace="as_received")
        self.assertEqual(len(clock.sleeps), len(expected))
        for actual, want in zip(clock.sleeps, expected):
            self.assertAlmostEqual(actual, want)
        self.assertFalse(summary["speed_shortfall"])
        self.assertAlmostEqual(summary["effective_speed"], float(speed), places=6)

    def _run(self, records: list[CaptureRecord], **kwargs: object) -> tuple[dict[str, object], FakeSock, Clock]:
        folder = Path(self._tmp())
        path = folder / "capture.f1udp"
        _write(path, records)
        clock = Clock()
        player, sock = _player(path, clock, **kwargs)
        summary = player.run()
        return summary, sock, clock

    def _tmp(self) -> str:
        import tempfile

        return tempfile.mkdtemp(prefix="replay-player-")


class ControlTests(unittest.TestCase):
    def test_pause_resume_stop_and_restart_from_another_thread(self) -> None:
        payloads = [_payload(1, UID, 0.0, b"A"), _payload(2, UID, 1.0, b"B")]
        records = [_record(payloads[0], 0), _record(payloads[1], 1_000_000_000)]
        path = Path(self._tmp()) / "capture.f1udp"
        _write(path, records)
        gate = Gate()
        sock = FakeSock()
        player = ReplayPlayer(
            path,
            host="127.0.0.1",
            port=19999,
            speed=1,
            pace="as_received",
            clock=gate.clock,
            sleep=gate.sleep,
            pause_poll_s=1e9,
            udp_socket=sock,  # type: ignore[arg-type]
        )
        thread = threading.Thread(target=player.run)
        thread.start()
        try:
            gate.wait_entered(1)
            self.assertEqual([item[0] for item in sock.sent], [payloads[0]])
            player.pause()
            gate.release()
            gate.wait_entered(2)
            self.assertEqual([item[0] for item in sock.sent], [payloads[0]])
            self.assertTrue(player.is_paused)
            player.resume()
            gate.release()
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertEqual([item[0] for item in sock.sent], payloads)
        finally:
            player.stop()
            gate.release()
            gate.release()
            thread.join(timeout=2)

    def test_stop_discards_the_packet_still_waiting(self) -> None:
        payloads = [_payload(1, UID, 0.0, b"A"), _payload(2, UID, 1.0, b"B")]
        path = Path(self._tmp()) / "capture.f1udp"
        _write(path, [_record(payloads[0], 0), _record(payloads[1], 1_000_000_000)])
        gate = Gate()
        sock = FakeSock()
        player = ReplayPlayer(
            path, host="127.0.0.1", port=19999, speed=1, pace="as_received",
            clock=gate.clock, sleep=gate.sleep, pause_poll_s=1e9, udp_socket=sock,  # type: ignore[arg-type]
        )
        thread = threading.Thread(target=player.run)
        thread.start()
        try:
            gate.wait_entered(1)
            player.stop()
            gate.release()
            thread.join(timeout=2)
            self.assertEqual([item[0] for item in sock.sent], [payloads[0]])
            self.assertTrue(player.summary["stopped"])  # type: ignore[index]
            self.assertEqual(player.summary["sent"], 1)  # type: ignore[index]
        finally:
            player.stop()
            gate.release()
            thread.join(timeout=2)

    def test_restart_plays_from_the_first_record(self) -> None:
        payloads = [_payload(1, UID, 0.0, b"A"), _payload(2, UID, 1.0, b"B")]
        path = Path(self._tmp()) / "capture.f1udp"
        _write(path, [_record(payloads[0], 0), _record(payloads[1], 1_000_000_000)])
        gate = Gate()
        sock = FakeSock()
        player = ReplayPlayer(
            path, host="127.0.0.1", port=19999, speed=1, pace="as_received",
            clock=gate.clock, sleep=gate.sleep, pause_poll_s=1e9, udp_socket=sock,  # type: ignore[arg-type]
        )
        thread = threading.Thread(target=player.run)
        thread.start()
        try:
            gate.wait_entered(1)
            player.restart()
            gate.release()
            gate.wait_entered(2)
            gate.release()
            thread.join(timeout=2)
            self.assertEqual([item[0] for item in sock.sent], [payloads[0], payloads[0], payloads[1]])
        finally:
            player.stop()
            gate.release()
            gate.release()
            thread.join(timeout=2)

    def test_repeat_sends_the_capture_again_in_order(self) -> None:
        payloads = [_payload(1, UID, 0.0, b"A"), _payload(6, UID, 1.0, b"B")]
        path = Path(self._tmp()) / "capture.f1udp"
        _write(path, [_record(payloads[0], 0), _record(payloads[1], 0)])
        clock = Clock()
        player, sock = _player(path, clock, speed="max", repeat=2)
        summary = player.run()
        self.assertEqual([item[0] for item in sock.sent], payloads + payloads)
        self.assertEqual(summary["sent"], 4)
        self.assertEqual(summary["passes_completed"], 2)
        self.assertEqual(summary["uid_changes"], 0)

    def test_interrupt_stops_cleanly_and_returns_a_summary(self) -> None:
        payloads = [_payload(1, UID, 0.0), _payload(2, UID, 1.0)]
        path = Path(self._tmp()) / "capture.f1udp"
        _write(path, [_record(payloads[0], 0), _record(payloads[1], 1_000_000_000)])

        def boom(_seconds: float) -> None:
            raise KeyboardInterrupt

        sock = FakeSock()
        player = ReplayPlayer(
            path, host="127.0.0.1", port=19999, speed=1, pace="as_received",
            clock=lambda: 0.0, sleep=boom, udp_socket=sock,  # type: ignore[arg-type]
        )
        summary = player.run()
        self.assertTrue(summary["interrupted"])
        self.assertEqual(summary["sent"], 1)
        self.assertEqual(sock.sent[0][0], payloads[0])

    def _tmp(self) -> str:
        import tempfile

        return tempfile.mkdtemp(prefix="replay-control-")


class RecordTests(unittest.TestCase):
    def test_malformed_records_are_skipped_and_order_is_kept(self) -> None:
        first = _payload(1, UID, 1.0, b"one")
        second = _payload(2, UID, 2.0, b"two")
        path = Path(self._tmp()) / "capture.f1udp"
        _write(
            path,
            [
                _record(first, 0),
                _record(b"\x01\x02", 1),
                _record(second, 2),
            ],
        )
        clock = Clock()
        player, sock = _player(path, clock, speed="max")
        summary = player.run()
        self.assertEqual([item[0] for item in sock.sent], [first, second])
        self.assertEqual(summary["sent"], 2)
        self.assertEqual(summary["malformed"], 1)
        self.assertEqual(summary["skipped"], 1)

    def test_truncated_capture_keeps_the_records_already_read(self) -> None:
        path = Path(self._tmp()) / "capture.f1udp"
        good = _payload(1, UID, 1.0, b"kept")
        _write(path, [_record(good, 0), _record(_payload(2, UID, 2.0), 1)])
        raw = path.read_bytes()
        path.write_bytes(raw[:-4])
        clock = Clock()
        player, sock = _player(path, clock, speed="max")
        summary = player.run()
        self.assertEqual([item[0] for item in sock.sent], [good])
        self.assertGreaterEqual(summary["malformed"], 1)
        self.assertGreaterEqual(summary["skipped"], 1)

    def test_session_uid_changes_are_counted_and_sending_continues(self) -> None:
        first = _payload(1, UID, 3.0, b"a")
        second = _payload(2, UID_B, 4.0, b"b")
        third = _payload(2, UID_B, 5.0, b"c")
        path = Path(self._tmp()) / "capture.f1udp"
        _write(path, [_record(first, 0), _record(second, 1), _record(third, 2)])
        seen: list[object] = []
        clock = Clock()
        player, sock = _player(
            path, clock, speed="max", on_progress=lambda progress: seen.append(progress.session_uid)
        )
        summary = player.run()
        self.assertEqual([item[0] for item in sock.sent], [first, second, third])
        self.assertEqual(summary["uid_changes"], 1)
        self.assertEqual(summary["uid_transitions"][0]["from_uid"], UID)
        self.assertEqual(summary["uid_transitions"][0]["to_uid"], UID_B)
        self.assertEqual(seen, [UID, UID_B, UID_B])

    def test_negative_receive_gap_does_not_sleep(self) -> None:
        path = Path(self._tmp()) / "capture.f1udp"
        _write(
            path,
            [
                _record(_payload(1, UID, 0.0), 5_000_000_000),
                _record(_payload(1, UID, 1.0), 1_000_000_000),
            ],
        )
        clock = Clock()
        player, sock = _player(path, clock, speed=1, pace="as_received")
        summary = player.run()
        self.assertEqual(clock.sleeps, [])
        self.assertEqual(summary["sent"], 2)
        self.assertEqual(len(sock.sent), 2)

    def _tmp(self) -> str:
        import tempfile

        return tempfile.mkdtemp(prefix="replay-records-")


class SafetyTests(unittest.TestCase):
    def test_live_port_is_refused_without_the_flag(self) -> None:
        player = ReplayPlayer("missing.f1udp", host="127.0.0.1", port=LIVE_UDP_PORT)
        with self.assertRaises(ReplaySafetyError) as caught:
            player.run()
        message = str(caught.exception)
        self.assertIn("20777", message)
        self.assertIn("allow_live_port", message)
        self.assertIn("game", message.lower())

    def test_live_port_is_allowed_when_requested(self) -> None:
        path = Path(self._tmp()) / "capture.f1udp"
        payload = _payload(1, UID, 1.0)
        _write(path, [_record(payload, 0)])
        sock = FakeSock()
        player = ReplayPlayer(
            path, host="127.0.0.1", port=LIVE_UDP_PORT, allow_live_port=True,
            speed="max", udp_socket=sock,  # type: ignore[arg-type]
        )
        summary = player.run()
        self.assertEqual(summary["sent"], 1)
        self.assertEqual(sock.sent[0][1], ("127.0.0.1", LIVE_UDP_PORT))
        self.assertEqual(sock.sent[0][0], payload)

    def test_remote_host_is_refused(self) -> None:
        for host in ("8.8.8.8", "0.0.0.0"):
            with self.subTest(host=host):
                player = ReplayPlayer("missing.f1udp", host=host, port=19999)
                with self.assertRaises(ReplaySafetyError) as caught:
                    player.run()
                self.assertIn("non-loopback", str(caught.exception))

    def _tmp(self) -> str:
        import tempfile

        return tempfile.mkdtemp(prefix="replay-safety-")


class SocketTests(unittest.TestCase):
    def test_raw_socket_receives_the_recorded_bytes_in_order(self) -> None:
        payloads = [
            _payload(1, UID, 1.0, b"\x10\x11"),
            _payload(2, UID, 2.0, b"\x20\x21"),
            _payload(3, UID, 3.0, b"\x30\x31"),
        ]
        folder = Path(self._tmp())
        path = folder / "capture.f1udp"
        _write(path, [_record(payload, index) for index, payload in enumerate(payloads)])
        with path.open("rb") as handle:
            metadata = read_header(handle)
        self.assertTrue(metadata.synthetic)
        self.assertIn("synthetic test data", metadata.notes)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.settimeout(1.0)
        try:
            player = ReplayPlayer(path, host="127.0.0.1", port=port, speed="max")
            summary = player.run()
            received = []
            for _ in payloads:
                data, _addr = sock.recvfrom(65535)
                received.append(data)
        finally:
            sock.close()
        self.assertEqual(summary["sent"], 3)
        self.assertEqual(received, payloads)

    def test_listener_state_receives_synthetic_packets(self) -> None:
        previous_diag = os.environ.get("F1_LIVE_DIAG")
        os.environ["F1_LIVE_DIAG"] = "0"
        try:
            self._listener_round_trip()
        finally:
            if previous_diag is None:
                os.environ.pop("F1_LIVE_DIAG", None)
            else:
                os.environ["F1_LIVE_DIAG"] = previous_diag

    def _listener_round_trip(self) -> None:
        reset_lifecycle()
        folder = Path(self._tmp())
        capture = folder / "capture.f1udp"
        document = {
            "packet_format": 2026,
            "game_year": 26,
            "session_uid": UID,
            "player_car_index": 0,
            "rows": [
                {
                    "kind": "session",
                    "session_time": 1.5,
                    "track_id": 17,
                    "total_laps": 57,
                    "track_length": 4318,
                    "session_type": 15,
                    "weather": 1,
                    "track_temperature": 30,
                    "air_temperature": 22,
                },
                {
                    "kind": "race_state",
                    "session_time": 2.5,
                    "lap_number": 7,
                    "position": 4,
                    "result_status": 2,
                    "lap_distance": 1500.5,
                    "total_distance": 20000.25,
                    "current_lap_time": 40000,
                    "last_lap_time": 90000,
                    "sector": 1,
                },
            ],
        }
        metadata = reconstruct_capture(document, capture, created_utc="2026-11-13T20:45:00Z")
        self.assertTrue(metadata.synthetic)
        self.assertEqual(metadata.fidelity, Fidelity.RECONSTRUCTED_UDP)
        self.assertIn("SYNTHETIC", metadata.notes)
        self.assertIn("RECONSTRUCTED_UDP", metadata.notes)
        self.assertIn("not a live capture", metadata.notes)
        state = TelemetryState()
        listener = UdpTelemetryListener(state, host="127.0.0.1", port=0, pg_sink=None, mysql_sink=None)
        listener.start()
        try:
            self.assertTrue(_wait(lambda: listener.get_status()["listening"]))
            bound = listener._socket
            self.assertIsNotNone(bound)
            port = bound.getsockname()[1]  # type: ignore[union-attr]
            player = ReplayPlayer(capture, host="127.0.0.1", port=port, speed="max")
            summary = player.run()
            self.assertEqual(summary["sent"], 2)
            self.assertTrue(
                _wait(lambda: state.get_latest()["lap"]["current_lap_num"] == 7)
            )
        finally:
            listener.stop()
            reset_lifecycle()
        status = listener.get_status()
        latest = state.get_latest()
        self.assertEqual(status["packet_count"], 2)
        self.assertGreaterEqual(status["parsed_count"], 2)
        self.assertEqual(latest["session_uid"], UID)
        self.assertEqual(latest["lap"]["current_lap_num"], 7)
        self.assertEqual(latest["race_state"]["lap_number"], 7)
        self.assertEqual(latest["session"]["track_id"], 17)

    def _tmp(self) -> str:
        import tempfile

        return tempfile.mkdtemp(prefix="replay-socket-")


class ReconstructTests(unittest.TestCase):
    def test_2026_rows_parse_back_to_the_input(self) -> None:
        document = {
            "packet_format": 2026,
            "game_year": 26,
            "session_uid": UID,
            "player_car_index": PLAYER,
            "rows": [
                {
                    "kind": "session",
                    "session_time": 12.5,
                    "frame_id": 8,
                    "weather": 1,
                    "track_temperature": 33,
                    "air_temperature": 22,
                    "total_laps": 57,
                    "track_length": 4318,
                    "session_type": 15,
                    "track_id": 17,
                    "session_time_left": 1200,
                    "session_duration": 3600,
                    "safety_car_status": 1,
                    "pit_speed_limit_kph": 80,
                    "pit_window_ideal_lap": 18,
                    "pit_window_latest_lap": 24,
                    "pit_rejoin_position": 7,
                    "sector2_start_m": 1500.0,
                    "sector3_start_m": 3500.0,
                    "forecast_accuracy": 1,
                    "weather_forecast": [
                        {
                            "session_type": 15,
                            "time_offset_min": 10,
                            "weather": 3,
                            "track_temperature": 28,
                            "track_temperature_change": 1,
                            "air_temperature": 22,
                            "air_temperature_change": -1,
                            "rain_percentage": 40,
                        }
                    ],
                },
                {
                    "kind": "race_state",
                    "session_time": 20.0,
                    "frame_id": 9,
                    "lap_number": 7,
                    "position": 4,
                    "result_status": 2,
                    "driver_status": 4,
                    "lap_distance": 1500.5,
                    "total_distance": 20000.25,
                    "current_lap_time": 40000,
                    "last_lap_time": 90000,
                    "sector": 1,
                    "sector1_time_ms": 28000,
                    "sector2_time_ms": 61500,
                    "delta_to_leader": 1500,
                    "pit_status": 1,
                    "num_pit_stops": 2,
                    "current_lap_invalid": 1,
                    "penalties": 5,
                },
                {
                    "kind": "event",
                    "session_time": 21.0,
                    "event_type": "RDFL",
                },
                {
                    "kind": "event",
                    "session_time": 22.0,
                    "event_type": "SCAR",
                    "safety_car_type": 2,
                    "event_details": {"event_type": 1},
                },
            ],
        }
        path = Path(self._tmp()) / "capture.f1udp"
        metadata = reconstruct_capture(document, path, created_utc="2026-11-13T20:45:00Z")
        self.assertEqual(metadata.fidelity, Fidelity.RECONSTRUCTED_UDP)
        self.assertTrue(metadata.synthetic)
        self.assertIn("RECONSTRUCTED_UDP", metadata.notes)
        self.assertIn("Missing numeric fields are stored as zero", metadata.notes)
        for family in OMITTED_PACKET_FAMILIES:
            self.assertIn(family, metadata.notes)
        with path.open("rb") as handle:
            stored = read_header(handle)
            records = list(iter_records(handle))
        self.assertEqual(stored, metadata)
        self.assertEqual(len(records), 4)
        session = parse_f1_packet(records[0].payload)
        lap = parse_f1_packet(records[1].payload)
        red_flag = parse_f1_packet(records[2].payload)
        scar = parse_f1_packet(records[3].payload)
        self.assertIsNotNone(session)
        self.assertEqual(session["session_uid"], UID)  # type: ignore[index]
        self.assertEqual(session["session_time"], 12.5)  # type: ignore[index]
        self.assertEqual(session["player_car_index"], PLAYER)  # type: ignore[index]
        self.assertEqual(session["session_data"]["weather"], 1)  # type: ignore[index]
        self.assertEqual(session["session_data"]["track_temperature"], 33)  # type: ignore[index]
        self.assertEqual(session["session_data"]["air_temperature"], 22)  # type: ignore[index]
        self.assertEqual(session["session_data"]["total_laps"], 57)  # type: ignore[index]
        self.assertEqual(session["session_data"]["track_length"], 4318)  # type: ignore[index]
        self.assertEqual(session["session_data"]["track_id"], 17)  # type: ignore[index]
        self.assertEqual(session["session"]["track_name"], "Austria")  # type: ignore[index]
        self.assertEqual(session["session_data"]["session_type"], 15)  # type: ignore[index]
        self.assertEqual(session["session_data"]["safety_car_status"], 1)  # type: ignore[index]
        self.assertEqual(session["session_data"]["pit_speed_limit_kph"], 80)  # type: ignore[index]
        self.assertEqual(session["session_data"]["pit_window_ideal_lap"], 18)  # type: ignore[index]
        self.assertEqual(session["session_data"]["pit_window_latest_lap"], 24)  # type: ignore[index]
        self.assertEqual(session["session_data"]["pit_rejoin_position"], 7)  # type: ignore[index]
        self.assertEqual(session["session_data"]["sector2_start_m"], 1500.0)  # type: ignore[index]
        self.assertEqual(session["session_data"]["sector3_start_m"], 3500.0)  # type: ignore[index]
        sample = session["session"]["weather_forecast"][0]  # type: ignore[index]
        self.assertEqual(sample["time_offset_min"], 10)
        self.assertEqual(sample["weather"], 3)
        self.assertEqual(sample["rain_percentage"], 40)
        self.assertEqual(sample["air_temperature_change"], -1)
        self.assertEqual(lap["player_car_index"], PLAYER)  # type: ignore[index]
        self.assertEqual(lap["session_time"], 20.0)  # type: ignore[index]
        race = lap["race_state"]  # type: ignore[index]
        self.assertEqual(race["lap_number"], 7)
        self.assertEqual(race["position"], 4)
        self.assertEqual(race["result_status"], 2)
        self.assertEqual(race["lap_distance"], 1500.5)
        self.assertEqual(race["total_distance"], 20000.25)
        self.assertEqual(race["current_lap_time"], 40000)
        self.assertEqual(race["last_lap_time"], 90000)
        self.assertEqual(race["sector"], 1)
        self.assertEqual(race["sector1_time_ms"], 28000)
        self.assertEqual(race["sector2_time_ms"], 61500)
        self.assertEqual(race["delta_to_leader"], 1500)
        self.assertEqual(race["pit_status"], 1)
        self.assertEqual(race["num_pit_stops"], 2)
        self.assertEqual(race["current_lap_invalid"], 1)
        self.assertEqual(race["penalties"], 5)
        self.assertEqual(red_flag["events"]["event_type"], "RDFL")  # type: ignore[index]
        self.assertEqual(red_flag["events"]["event_details"], {})  # type: ignore[index]
        self.assertEqual(scar["events"]["event_type"], "SCAR")  # type: ignore[index]
        self.assertEqual(scar["events"]["event_details"]["safety_car_type"], 2)  # type: ignore[index]
        self.assertEqual(scar["events"]["event_details"]["event_type"], 1)  # type: ignore[index]
        progress: list[object] = []
        clock = Clock()
        player, _sock = _player(path, clock, speed="max", on_progress=lambda item: progress.append(item))
        summary = player.run()
        self.assertEqual(summary["sent"], 4)
        laps = [item.lap for item in progress]
        self.assertIn(7, laps)
        self.assertEqual(summary["last_lap"], 7)
        self.assertEqual(summary["last_session_uid"], UID)

    def test_2025_session_and_lap_and_omitted_air_temperature_is_zero(self) -> None:
        rows = [
            {
                "kind": "session",
                "packet_format": 2025,
                "game_year": 25,
                "session_uid": 77,
                "player_car_index": 3,
                "session_time": 4.0,
                "weather": 2,
                "track_temperature": 28,
                "total_laps": 50,
                "track_length": 5000,
                "session_type": 10,
                "track_id": 7,
                "sector2_start_m": 1500.0,
                "sector3_start_m": 3500.0,
            },
            {
                "kind": "lap",
                "packet_format": 2025,
                "session_uid": 77,
                "player_car_index": 3,
                "session_time": 5.0,
                "lap_number": 4,
                "position": 5,
                "result_status": 2,
                "lap_distance": 4000.0,
                "total_distance": 20000.0,
                "current_lap_time": 70000,
                "last_lap_time": 88000,
                "sector": 2,
            },
        ]
        path = Path(self._tmp()) / "f1-2025.f1udp"
        metadata = reconstruct_capture(rows, path, created_utc="2026-11-13T20:45:00Z")
        self.assertEqual(metadata.packet_format, 2025)
        self.assertIn("zero", metadata.notes)
        with path.open("rb") as handle:
            read_header(handle)
            packets = [record.payload for record in iter_records(handle)]
        session = parse_f1_packet(packets[0])
        lap = parse_f1_packet(packets[1])
        self.assertEqual(session["packet_format"], 2025)  # type: ignore[index]
        self.assertEqual(session["session_data"]["air_temperature"], 0)  # type: ignore[index]
        self.assertEqual(session["session_data"]["weather"], 2)  # type: ignore[index]
        self.assertEqual(session["session"]["track_name"], "Silverstone")  # type: ignore[index]
        self.assertEqual(session["session_data"]["sector2_start_m"], 1500.0)  # type: ignore[index]
        self.assertEqual(lap["player_car_index"], 3)  # type: ignore[index]
        self.assertEqual(lap["race_state"]["lap_number"], 4)  # type: ignore[index]
        self.assertEqual(lap["race_state"]["position"], 5)  # type: ignore[index]
        self.assertEqual(lap["race_state"]["last_lap_time"], 88000)  # type: ignore[index]

    def test_jsonl_track_argument_and_refuses_to_overwrite_or_invent_events(self) -> None:
        folder = Path(self._tmp())
        source = folder / "rows.jsonl"
        source.write_text(
            "\n".join(
                [
                    '{"kind":"session","session_time":1,"weather":0,"session_type":15,"total_laps":10,"track_length":4000}',
                    '{"kind":"race_state","session_time":2,"lap_number":2,"position":1,"result_status":2,"lap_distance":100,"total_distance":4100,"current_lap_time":30000,"last_lap_time":80000}',
                    '{"kind":"note","comment":"ignored"}',
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        out = folder / "out.f1udp"
        metadata = reconstruct_capture(
            source, out, session_uid=UID, track="Austria", created_utc="2026-11-13T20:45:00Z"
        )
        self.assertIn("Austria", metadata.notes)
        self.assertIn("Skipped 1", metadata.notes)
        with out.open("rb") as handle:
            read_header(handle)
            session = parse_f1_packet(next(iter_records(handle)).payload)
        self.assertEqual(session["session_uid"], UID)  # type: ignore[index]
        self.assertEqual(session["session_data"]["track_id"], 17)  # type: ignore[index]
        with self.assertRaises(ReconstructError):
            reconstruct_capture(source, out, session_uid=UID, track="Austria")
        with self.assertRaises(ReconstructError):
            reconstruct_capture([{"kind": "event", "event_type": "COLL"}], folder / "bad.f1udp")
        with self.assertRaises(ReconstructError):
            reconstruct_capture([{"kind": "session"}], folder / "bad.f1udp", track="Not A Circuit")

    def test_explicit_track_id_is_not_replaced(self) -> None:
        path = Path(self._tmp()) / "capture.f1udp"
        reconstruct_capture(
            [{"kind": "session", "packet_format": 2026, "session_uid": 5, "track_id": 11, "session_time": 1.0}],
            path,
            track="Austria",
            created_utc="2026-11-13T20:45:00Z",
        )
        with path.open("rb") as handle:
            read_header(handle)
            parsed = parse_f1_packet(next(iter_records(handle)).payload)
        self.assertEqual(parsed["session_data"]["track_id"], 11)  # type: ignore[index]

    def _tmp(self) -> str:
        import tempfile

        return tempfile.mkdtemp(prefix="replay-reconstruct-")


def _wait(predicate: object, timeout: float = 2.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():  # type: ignore[operator]
            return True
        time.sleep(0.01)
    return False


class HeaderRoundTripSmoke(unittest.TestCase):
    def test_capture_round_trip_helper_matches_the_contract(self) -> None:
        buffer = io.BytesIO()
        payload = _payload(2, UID, 1.0)
        metadata = CaptureMetadata(
            created_utc="2026-11-13T20:45:00Z",
            host="127.0.0.1",
            port=1,
            fidelity=Fidelity.RECONSTRUCTED_UDP,
            record_count=1,
            packet_id_counts={2: 1},
            session_uids=(UID,),
            notes="synthetic test data",
        )
        write_header(buffer, metadata)
        write_record(buffer, _record(payload, 0))
        buffer.seek(0)
        self.assertEqual(read_header(buffer).synthetic, True)
        self.assertEqual(list(iter_records(buffer))[0].payload, payload)


def _schema_doc(columns: dict[str, list[str]]) -> dict[str, object]:
    return {
        "replay_format_version": 1,
        "kind": "database_schema",
        "tables": [
            {
                "schema": "public",
                "name": name,
                "columns": [
                    {"name": column, "data_type": "bigint", "udt_name": "int8", "nullable": True, "position": index}
                    for index, column in enumerate(columns_for_table, start=1)
                ],
            }
            for name, columns_for_table in columns.items()
        ],
    }


class ExportAdapterTests(unittest.TestCase):
    def test_processed_jsonl_parses_back_and_stays_labelled(self) -> None:
        folder = Path(self._tmp())
        schema = _schema_doc(
            {
                "session": [
                    "session_uid",
                    "track_id",
                    "session_type",
                    "total_laps_configured",
                    "game_version",
                    "primary_vehicle_idx",
                    "first_session_time",
                    "sector2_start_m",
                    "sector3_start_m",
                ],
                "race_state": [
                    "session_uid",
                    "session_time",
                    "frame_id",
                    "vehicle_idx",
                    "lap_number",
                    "position",
                    "result_status",
                    "lap_distance",
                    "total_distance",
                    "current_lap_time",
                    "last_lap_time",
                    "sector",
                ],
                "session_event": ["session_uid", "session_time", "frame_id", "event_type", "event_details"],
                "driver_input": ["session_uid", "session_time", "frame_id", "vehicle_idx"],
            }
        )
        (folder / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
        signed_uid = -5
        wire_uid = (1 << 64) - 5
        lines = [
            {
                "schema": "public",
                "table": "session",
                "row": {
                    "session_uid": signed_uid,
                    "track_id": 17,
                    "session_type": 15,
                    "total_laps_configured": 57,
                    "game_version": 2026,
                    "primary_vehicle_idx": 5,
                    "first_session_time": 12.5,
                    "sector2_start_m": 1500.0,
                    "sector3_start_m": 3500.0,
                },
            },
            {
                "schema": "public",
                "table": "race_state",
                "row": {
                    "session_uid": signed_uid,
                    "session_time": 20.0,
                    "frame_id": 9,
                    "vehicle_idx": 5,
                    "lap_number": 7,
                    "position": 4,
                    "result_status": 2,
                    "lap_distance": 1500.5,
                    "total_distance": 20000.25,
                    "current_lap_time": 40000,
                    "last_lap_time": 90000,
                    "sector": 1,
                    "not_in_schema": 99,
                },
            },
            {
                "schema": "public",
                "table": "session_event",
                "row": {
                    "session_uid": signed_uid,
                    "session_time": 21.0,
                    "frame_id": 10,
                    "event_type": "RDFL",
                },
            },
            {
                "schema": "public",
                "table": "session_event",
                "row": {
                    "session_uid": signed_uid,
                    "session_time": 22.0,
                    "frame_id": 11,
                    "event_type": "SCAR",
                    "event_details": {"safety_car_type": 2, "event_type": 1},
                },
            },
            {
                "schema": "public",
                "table": "session_event",
                "row": {
                    "session_uid": signed_uid,
                    "session_time": 23.0,
                    "frame_id": 12,
                    "event_type": "COLL",
                },
            },
            {
                "schema": "public",
                "table": "driver_input",
                "row": {"session_uid": signed_uid, "session_time": 20.0, "frame_id": 9, "vehicle_idx": 5},
            },
        ]
        processed = folder / "processed.jsonl"
        processed.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        out = folder / "capture.f1udp"
        metadata = reconstruct_capture(folder, out, created_utc="2026-11-13T21:10:00Z")
        self.assertTrue(metadata.synthetic)
        self.assertEqual(metadata.fidelity, Fidelity.RECONSTRUCTED_UDP)
        self.assertIn("RECONSTRUCTED_UDP", metadata.notes)
        self.assertIn("schema.json", metadata.notes)
        self.assertIn("require_columns", metadata.notes)
        self.assertIn("Skipped 1 export rows", metadata.notes)
        self.assertIn("Skipped 1 session_event", metadata.notes)
        with out.open("rb") as handle:
            read_header(handle)
            packets = [record.payload for record in iter_records(handle)]
        self.assertEqual(len(packets), 4)
        session = parse_f1_packet(packets[0])
        lap = parse_f1_packet(packets[1])
        red_flag = parse_f1_packet(packets[2])
        scar = parse_f1_packet(packets[3])
        self.assertEqual(session["packet_format"], 2026)  # type: ignore[index]
        self.assertEqual(session["session_uid"], wire_uid)  # type: ignore[index]
        self.assertEqual(session["session_time"], 12.5)  # type: ignore[index]
        self.assertEqual(session["player_car_index"], 5)  # type: ignore[index]
        self.assertEqual(session["session_data"]["track_id"], 17)  # type: ignore[index]
        self.assertEqual(session["session"]["track_name"], "Austria")  # type: ignore[index]
        self.assertEqual(session["session_data"]["total_laps"], 57)  # type: ignore[index]
        self.assertEqual(session["session_data"]["session_type"], 15)  # type: ignore[index]
        self.assertEqual(lap["session_uid"], wire_uid)  # type: ignore[index]
        self.assertEqual(lap["player_car_index"], 5)  # type: ignore[index]
        self.assertEqual(lap["race_state"]["lap_number"], 7)  # type: ignore[index]
        self.assertEqual(lap["race_state"]["position"], 4)  # type: ignore[index]
        self.assertEqual(lap["race_state"]["last_lap_time"], 90000)  # type: ignore[index]
        self.assertEqual(red_flag["events"]["event_type"], "RDFL")  # type: ignore[index]
        self.assertEqual(scar["events"]["event_details"]["safety_car_type"], 2)  # type: ignore[index]
        self.assertEqual(metadata.session_uids, (wire_uid,))

    def test_a_column_absent_from_schema_json_is_not_used(self) -> None:
        schema = _schema_doc(
            {
                "race_state": [
                    "session_uid",
                    "session_time",
                    "frame_id",
                    "vehicle_idx",
                    "lap_number",
                    "result_status",
                ]
            }
        )
        rows, _defaults, _note = adapt_export_records(
            [
                {
                    "table": "race_state",
                    "row": {
                        "session_uid": 7,
                        "session_time": 2.0,
                        "frame_id": 1,
                        "vehicle_idx": 0,
                        "lap_number": 4,
                        "result_status": 0,
                        "position": 9,
                    },
                }
            ],
            schema,
        )
        self.assertNotIn("position", rows[0])
        self.assertEqual(rows[0]["lap_number"], 4)

    def test_missing_schema_column_fails_loudly(self) -> None:
        schema = _schema_doc(
            {"race_state": ["session_uid", "session_time", "frame_id", "vehicle_idx"]}
        )
        record = {
            "table": "race_state",
            "row": {"session_uid": 1, "session_time": 1.0, "frame_id": 1, "vehicle_idx": 0, "lap_number": 2},
        }
        with self.assertRaises(ExportError) as caught:
            adapt_export_records([record], schema)
        self.assertIn("lap_number", str(caught.exception))
        self.assertIn("race_state", str(caught.exception))

    def test_reconstruct_frames_line_uses_the_same_adapter(self) -> None:
        schema = _schema_doc(
            {
                "race_state": [
                    "session_uid",
                    "session_time",
                    "frame_id",
                    "vehicle_idx",
                    "lap_number",
                    "position",
                    "result_status",
                    "lap_distance",
                    "total_distance",
                    "current_lap_time",
                    "last_lap_time",
                ]
            }
        )
        folder = Path(self._tmp())
        frames = folder / "reconstruct_frames.jsonl"
        frames.write_text(
            json.dumps(
                {
                    "session_time": 3.0,
                    "frame_id": 4,
                    "rows": {
                        "race_state": [
                            {
                                "session_uid": 11,
                                "session_time": 3.0,
                                "frame_id": 4,
                                "vehicle_idx": 0,
                                "lap_number": 2,
                                "position": 1,
                                "result_status": 2,
                                "lap_distance": 100.0,
                                "total_distance": 4100.0,
                                "current_lap_time": 30000,
                                "last_lap_time": 80000,
                            }
                        ]
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        out = folder / "capture.f1udp"
        metadata = reconstruct_capture(frames, out, schema=schema, created_utc="2026-11-13T21:10:00Z")
        self.assertTrue(metadata.synthetic)
        with out.open("rb") as handle:
            read_header(handle)
            parsed = parse_f1_packet(next(iter_records(handle)).payload)
        self.assertEqual(parsed["race_state"]["lap_number"], 2)  # type: ignore[index]
        self.assertEqual(parsed["session_uid"], 11)  # type: ignore[index]

    def _tmp(self) -> str:
        import tempfile

        return tempfile.mkdtemp(prefix="replay-export-adapt-")


if __name__ == "__main__":
    unittest.main()
