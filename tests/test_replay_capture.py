"""Raw UDP capture: byte-for-byte records, queue drops, caps, and controls."""
from __future__ import annotations

import asyncio
import io
import os
import socket
import struct
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.parser import HEADER_FORMAT, parse_f1_packet  # noqa: E402
from telemetry.replay.capture import (  # noqa: E402
    DEFAULT_MAX_FILE_BYTES,
    DEFAULT_MAX_RECORDING_BYTES,
    SESSION_UID_OFFSET,
    CaptureRecorder,
    idle_status,
    recorder_from_env,
    recording_enabled_from_env,
    recordings_root_from_env,
)
from telemetry.replay.contract import (  # noqa: E402
    CAPTURE_FILENAME,
    HEADER_SIZE,
    MAX_PAYLOAD_BYTES,
    METADATA_FILENAME,
    CaptureMetadata,
    Fidelity,
    iter_records,
    read_header,
    recording_directory,
    write_header,
)
from telemetry.state import TelemetryState  # noqa: E402
from telemetry.udp_listener import UdpTelemetryListener  # noqa: E402

UID_A = 2700679692537707
UID_B = (1 << 64) - 9
_OFFER_BOUND_NS = 250_000


def _packet(packet_id: int, uid: int = UID_A, frame: int = 1, body: bytes = b"") -> bytes:
    header = struct.pack(
        HEADER_FORMAT, 2026, 26, 1, 0, 1, packet_id, uid, 1.5, frame, frame, 0, 255
    )
    return header + body


def _event(uid: int, frame: int = 1) -> bytes:
    return _packet(3, uid, frame) + b"RDFL" + bytes(12)


def _frame(payload: bytes) -> int:
    return struct.unpack_from("<I", payload, 19)[0]


def _wait(predicate, timeout: float = 3.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def _read_capture(directory: Path):
    with (directory / CAPTURE_FILENAME).open("rb") as handle:
        header = read_header(handle)
        records = list(iter_records(handle))
    meta = CaptureMetadata.from_json((directory / METADATA_FILENAME).read_text(encoding="utf-8"))
    return header, records, meta


def _opening_header_size(host: str, port: int) -> int:
    metadata = CaptureMetadata(
        created_utc="2026-11-13T00:00:00Z",
        host=host,
        port=port,
        fidelity=Fidelity.RAW_UDP,
    )
    buffer = io.BytesIO()
    write_header(buffer, metadata)
    return len(buffer.getvalue())


def _recorder(root: Path, **kwargs) -> CaptureRecorder:
    params = {
        "max_file_bytes": None,
        "max_recording_bytes": None,
        "flush_interval_s": 0.05,
    }
    params.update(kwargs)
    return CaptureRecorder("127.0.0.1", 20777, root=root, **params)


def _free_udp_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
    finally:
        probe.close()


def _load_main():
    """Import the app without letting it attach to the live telemetry database."""
    if "main" in sys.modules:
        return sys.modules["main"]
    with mock.patch.dict(
        os.environ,
        {"F1_PG_ENABLED": "0", "F1_MYSQL_ENABLED": "0", "F1_UDP_RECORD": "0"},
    ):
        import main

        return main


class CaptureRecorderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._close_tmp)

    def _close_tmp(self) -> None:
        recorder = getattr(self, "recorder", None)
        if recorder is not None:
            recorder._release_writer.set()
            recorder.stop(timeout=10.0)
        self._tmp.cleanup()

    def test_session_uid_offset_matches_the_parser_header(self) -> None:
        payload = _packet(9, UID_B, frame=4)
        self.assertEqual(len(payload), HEADER_SIZE)
        self.assertEqual(struct.unpack_from("<Q", payload, SESSION_UID_OFFSET)[0], UID_B)
        self.assertEqual(payload[6], 9)
        source = Path(BACKEND / "telemetry" / "replay" / "capture.py").read_text(encoding="utf-8")
        self.assertNotIn("parse_f1_packet", source)
        self.assertNotIn("telemetry.parser", source)

    def test_round_trip_keeps_dropped_parser_ids_and_short_packets(self) -> None:
        payloads = [
            bytes([0, 0, 0, 0, 0, 0, 14]),
            _packet(9, UID_A, frame=1),
            _packet(14, UID_A, frame=2),
            _packet(99, UID_A, frame=3),
            b"",
            b"\xab",
            _event(UID_B, frame=7),
            _packet(9, UID_A, frame=8),
        ]
        self.assertIsNone(parse_f1_packet(payloads[1]))
        self.assertIsNone(parse_f1_packet(payloads[2]))
        self.assertIsNone(parse_f1_packet(payloads[3]))
        self.assertIsNotNone(parse_f1_packet(payloads[6]))

        self.recorder = _recorder(self.root)
        self.recorder.start()
        before_unix = time.time_ns()
        before_mono = time.monotonic_ns()
        for payload in payloads:
            self.recorder.offer(payload, ("127.0.0.1", 44000))
            time.sleep(0.002)
        after_unix = time.time_ns()
        after_mono = time.monotonic_ns()
        self.assertTrue(_wait(lambda: self.recorder.status()["record_count"] >= len(payloads)))
        self.recorder.stop()

        status = self.recorder.status()
        self.assertEqual(status["state"], "stopped")
        self.assertEqual(status["reason"], "user")
        self.assertEqual(status["record_count"], len(payloads))
        self.assertEqual(status["dropped_count"], 0)
        directory = Path(status["path"])
        self.assertTrue(directory.name.endswith(f"_{UID_A}"))
        self.assertFalse(directory.name.endswith(f"_{UID_B}"))
        header, records, meta = _read_capture(directory)
        self.assertEqual([record.payload for record in records], payloads)
        self.assertEqual(header.to_dict(), meta.to_dict())
        self.assertEqual(meta.fidelity, Fidelity.RAW_UDP)
        self.assertFalse(meta.synthetic)
        self.assertEqual(meta.packet_format, 2026)
        self.assertEqual(meta.game_year, 26)
        self.assertEqual(meta.session_uids, (UID_A, UID_B))
        self.assertEqual(meta.packet_id_counts[9], 2)
        self.assertEqual(meta.packet_id_counts[14], 2)
        self.assertEqual(meta.packet_id_counts[99], 1)
        self.assertEqual(meta.packet_id_counts[3], 1)
        self.assertEqual(meta.record_count, len(payloads))
        self.assertIn("session uid changed", meta.notes)
        for record in records:
            self.assertEqual(record.source_address, ("127.0.0.1", 44000))
            self.assertGreaterEqual(record.recv_unix_ns, before_unix)
            self.assertLessEqual(record.recv_unix_ns, after_unix + 1_000_000_000)
            self.assertGreaterEqual(record.recv_monotonic_ns, before_mono)
            self.assertLessEqual(record.recv_monotonic_ns, after_mono + 1_000_000_000)
        for previous, nxt in zip(records, records[1:]):
            self.assertLessEqual(previous.recv_monotonic_ns, nxt.recv_monotonic_ns)
            self.assertLessEqual(previous.recv_unix_ns, nxt.recv_unix_ns)
        self.assertLess(records[0].recv_monotonic_ns, records[-1].recv_monotonic_ns)

    def test_zero_uid_stays_unknown_until_the_first_real_uid(self) -> None:
        self.recorder = _recorder(self.root)
        self.recorder.start()
        self.recorder.offer(_packet(9, 0, frame=1), ("127.0.0.1", 1))
        self.assertTrue(_wait(lambda: self.recorder.status()["record_count"] >= 1))
        self.assertTrue(str(self.recorder.status()["path"]).endswith("_unknown"))
        self.recorder.offer(_packet(9, UID_A, frame=2), ("127.0.0.1", 1))
        self.assertTrue(_wait(lambda: str(self.recorder.status()["path"]).endswith(f"_{UID_A}")))
        self.recorder.stop()
        status = self.recorder.status()
        self.assertEqual(status["session_uids"], [UID_A])
        _, records, meta = _read_capture(Path(status["path"]))
        self.assertEqual(len(records), 2)
        self.assertEqual(meta.session_uids, (UID_A,))

    def test_uid_change_stays_in_one_file(self) -> None:
        self.recorder = _recorder(self.root)
        with self.assertLogs("telemetry.replay.capture", level="INFO") as logs:
            self.recorder.start()
            self.recorder.offer(_packet(9, UID_A, frame=1), ("::1", 9))
            self.recorder.offer(_packet(14, UID_B, frame=2), ("::1", 9))
            self.assertTrue(_wait(lambda: self.recorder.status()["record_count"] >= 2))
            self.recorder.stop()
        status = self.recorder.status()
        self.assertTrue(str(status["path"]).endswith(f"_{UID_A}"))
        self.assertEqual(status["session_uids"], [UID_A, UID_B])
        _, records, _meta = _read_capture(Path(status["path"]))
        self.assertEqual([record.payload for record in records], [
            _packet(9, UID_A, frame=1),
            _packet(14, UID_B, frame=2),
        ])
        self.assertEqual(records[0].source_host, "::1")
        self.assertTrue(any("session uid changed" in record.getMessage() for record in logs.records))

    def test_rename_does_not_overwrite_an_existing_directory(self) -> None:
        moment = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)
        created = "2026-11-13T12:00:00Z"
        leaf = recording_directory(created, UID_A).split("/", 1)[1]
        target = self.root / leaf
        target.mkdir()
        (target / "marker").write_text("keep", encoding="utf-8")
        self.recorder = _recorder(self.root, clock=lambda: moment)
        self.recorder.start()
        self.recorder.offer(_packet(9, UID_A), ("127.0.0.1", 1))
        self.assertTrue(_wait(lambda: self.recorder.status()["record_count"] >= 1))
        self.recorder.stop()
        self.assertEqual((target / "marker").read_text(encoding="utf-8"), "keep")
        status = self.recorder.status()
        self.assertTrue(str(status["path"]).endswith("_unknown"))
        self.assertEqual(status["session_uids"], [UID_A])

    def test_rename_that_fails_while_open_is_retried_after_close(self) -> None:
        real_rename = Path.rename
        seen = {"calls": 0, "open_on_first": None, "open_on_retry": "missing"}

        def rename(path: Path, target: Path) -> Path:
            seen["calls"] += 1
            if seen["calls"] == 1:
                seen["open_on_first"] = self.recorder._fp
                raise OSError("The process cannot access the file because it is being used")
            seen["open_on_retry"] = self.recorder._fp
            return real_rename(path, target)

        self.recorder = _recorder(self.root)
        with mock.patch.object(Path, "rename", rename):
            self.recorder.start()
            self.recorder.offer(_packet(9, UID_A, frame=1), ("127.0.0.1", 1))
            self.assertTrue(_wait(lambda: seen["calls"] >= 1))
            self.assertTrue(str(self.recorder.status()["path"]).endswith("_unknown"))
            self.recorder.stop()
        self.assertIsNotNone(seen["open_on_first"])
        self.assertIsNone(seen["open_on_retry"])
        self.assertGreaterEqual(seen["calls"], 2)
        status = self.recorder.status()
        self.assertTrue(str(status["path"]).endswith(f"_{UID_A}"))
        self.assertFalse(str(status["path"]).endswith("_unknown"))
        _, records, meta = _read_capture(Path(status["path"]))
        self.assertEqual([record.payload for record in records], [_packet(9, UID_A, frame=1)])
        self.assertEqual(meta.session_uids, (UID_A,))
        self.assertEqual([path.name for path in self.root.iterdir() if path.name.endswith("_unknown")], [])

    def test_existing_stamp_is_not_overwritten(self) -> None:
        moment = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)
        created = "2026-11-13T12:00:00Z"
        leaf = recording_directory(created, None).split("/", 1)[1]
        taken = self.root / leaf
        taken.mkdir()
        (taken / "marker").write_text("keep", encoding="utf-8")
        self.recorder = _recorder(self.root, clock=lambda: moment)
        self.recorder.start()
        self.recorder.stop()
        self.assertEqual((taken / "marker").read_text(encoding="utf-8"), "keep")
        path = Path(self.recorder.status()["path"])
        self.assertNotEqual(path, taken)
        self.assertTrue(path.name.endswith("_unknown"))
        _header, records, meta = _read_capture(path)
        self.assertEqual(records, [])
        self.assertEqual(meta.created_utc, "2026-11-13T12:00:01Z")

    def test_queue_drops_oldest_without_blocking(self) -> None:
        self.recorder = _recorder(self.root, queue_max=2)
        self.recorder._release_writer.clear()
        self.recorder.start()
        payloads = [_packet(9, frame=i) for i in range(6)]
        started = time.perf_counter()
        for payload in payloads:
            self.recorder.offer(payload, ("127.0.0.1", 5))
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.5)
        self.assertEqual(self.recorder.status()["dropped_count"], 4)
        self.recorder._release_writer.set()
        self.recorder.stop()
        _, records, meta = _read_capture(Path(self.recorder.status()["path"]))
        self.assertEqual([record.payload for record in records], payloads[-2:])
        self.assertEqual(meta.dropped_count, 4)
        self.assertEqual(meta.record_count, 2)

    def test_full_queue_of_one_thousand_offers_stays_nonblocking(self) -> None:
        self.recorder = _recorder(self.root, queue_max=2)
        self.recorder._release_writer.clear()
        self.recorder.start()
        started = time.perf_counter()
        for frame in range(1000):
            self.recorder.offer(_packet(14, frame=frame), ("127.0.0.1", 5))
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 1.0)
        self.assertEqual(self.recorder.status()["dropped_count"], 998)
        self.recorder._release_writer.set()
        self.recorder.stop()
        _, records, _meta = _read_capture(Path(self.recorder.status()["path"]))
        self.assertEqual([_frame(record.payload) for record in records], [998, 999])

    def test_disk_error_disables_recording_and_logs_once(self) -> None:
        self.recorder = _recorder(self.root)
        with self.assertLogs("telemetry.replay.capture", level="ERROR") as logs:
            with mock.patch(
                "telemetry.replay.capture.write_record",
                side_effect=OSError("no space left"),
            ):
                self.recorder.start()
                self.recorder.offer(_packet(9, frame=1), ("127.0.0.1", 1))
                self.recorder.offer(_packet(9, frame=2), ("127.0.0.1", 1))
                self.assertTrue(_wait(lambda: self.recorder.status()["state"] == "error"))
                self.recorder.offer(_packet(9, frame=3), ("127.0.0.1", 1))
                self.recorder.offer(None, None)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("no space left", logs.records[0].getMessage())
        status = self.recorder.status()
        self.assertEqual(status["state"], "error")
        self.assertEqual(status["reason"], "disk_error")
        self.assertEqual(status["record_count"], 0)
        self.assertGreaterEqual(status["dropped_count"], 1)
        self.recorder.stop()
        self.assertEqual(self.recorder.status()["state"], "error")
        self.assertEqual(self.recorder.status()["record_count"], 0)

    def test_file_byte_cap_keeps_a_prefix_and_stops(self) -> None:
        header_size = _opening_header_size("127.0.0.1", 20777)
        one_record = 18 + len(b"127.0.0.1") + 6 + HEADER_SIZE
        self.recorder = _recorder(
            self.root,
            max_file_bytes=header_size + one_record,
            max_recording_bytes=None,
        )
        self.recorder._release_writer.clear()
        self.recorder.start()
        payloads = [_packet(9, frame=i) for i in range(5)]
        for payload in payloads:
            self.recorder.offer(payload, ("127.0.0.1", 5))
        self.recorder._release_writer.set()
        self.assertTrue(_wait(lambda: self.recorder.status()["state"] == "stopped"))
        status = self.recorder.status()
        self.assertEqual(status["reason"], "max_file_bytes")
        self.assertEqual(status["record_count"], 1)
        self.assertGreaterEqual(status["dropped_count"], 1)
        directory = Path(status["path"])
        _, records, meta = _read_capture(directory)
        self.assertEqual(records[0].payload, payloads[0])
        self.assertLessEqual(directory.joinpath(CAPTURE_FILENAME).stat().st_size, header_size + one_record + 8192)
        self.assertEqual(meta.record_count, 1)

    def test_recording_byte_cap_stops_without_rotating(self) -> None:
        header_size = _opening_header_size("127.0.0.1", 20777)
        one_record = 18 + len(b"127.0.0.1") + 6 + HEADER_SIZE
        self.recorder = _recorder(
            self.root,
            max_file_bytes=None,
            max_recording_bytes=header_size + one_record,
        )
        self.recorder.start()
        for frame in range(4):
            self.recorder.offer(_packet(99, frame=frame), ("127.0.0.1", 5))
        self.assertTrue(_wait(lambda: self.recorder.status()["state"] == "stopped"))
        status = self.recorder.status()
        self.assertEqual(status["reason"], "max_recording_bytes")
        self.assertEqual(status["record_count"], 1)
        children = [path.name for path in Path(status["path"]).iterdir()]
        self.assertEqual(sorted(children), [CAPTURE_FILENAME, METADATA_FILENAME])

    def test_header_larger_than_the_cap_stores_no_datagrams(self) -> None:
        self.recorder = _recorder(self.root, max_file_bytes=1, max_recording_bytes=None)
        self.recorder.start()
        self.assertTrue(_wait(lambda: self.recorder.status()["state"] == "stopped"))
        status = self.recorder.status()
        self.assertEqual(status["reason"], "max_file_bytes")
        self.assertEqual(status["record_count"], 0)
        header, records, _meta = _read_capture(Path(status["path"]))
        self.assertEqual(records, [])
        self.assertEqual(header.fidelity, Fidelity.RAW_UDP)

    def test_duration_keeps_packets_received_inside_the_window(self) -> None:
        self.recorder = _recorder(self.root, max_duration_s=0.2)
        self.recorder.start()
        first = _packet(9, frame=1)
        second = _packet(14, frame=2)
        self.recorder.offer(first, ("127.0.0.1", 1))
        self.assertTrue(_wait(lambda: self.recorder.status()["record_count"] >= 1))
        time.sleep(0.35)
        self.recorder.offer(second, ("127.0.0.1", 1))
        self.assertTrue(_wait(lambda: self.recorder.status()["state"] == "stopped"))
        status = self.recorder.status()
        self.assertEqual(status["reason"], "max_duration")
        _, records, _meta = _read_capture(Path(status["path"]))
        self.assertEqual([record.payload for record in records], [first])
        self.assertGreaterEqual(status["dropped_count"], 1)

    def test_meta_is_updated_before_stop_and_finalized_after(self) -> None:
        self.recorder = _recorder(self.root, flush_interval_s=0.05)
        self.recorder.start()
        self.assertTrue(_wait(lambda: self.recorder.status()["path"] is not None))
        self.recorder.offer(_packet(9, frame=1), ("127.0.0.1", 1))

        def meta_count() -> int:
            path = self.recorder.status()["path"]
            if not path:
                return 0
            meta_path = Path(path) / METADATA_FILENAME
            if not meta_path.exists():
                return 0
            return CaptureMetadata.from_json(meta_path.read_text(encoding="utf-8")).record_count

        self.assertTrue(_wait(meta_count))
        directory = Path(self.recorder.status()["path"])
        with (directory / CAPTURE_FILENAME).open("rb") as handle:
            live_header = read_header(handle)
        self.assertEqual(live_header.record_count, 0)
        self.recorder.stop()
        header, _records, meta = _read_capture(Path(self.recorder.status()["path"]))
        self.assertEqual(header.record_count, 1)
        self.assertEqual(header.to_dict(), meta.to_dict())

    def test_offer_never_raises_and_copies_a_mutable_buffer(self) -> None:
        self.recorder = _recorder(self.root)
        self.recorder.offer(None, None)
        self.recorder._release_writer.clear()
        self.recorder.start()
        payload = bytearray(_packet(9, frame=3))
        self.recorder.offer(payload, ("127.0.0.1", 8))
        payload[6] = 99
        self.recorder.offer(b"x" * (MAX_PAYLOAD_BYTES + 1), ("127.0.0.1", 8))
        self.recorder.offer(b"ok", "not-a-tuple")
        self.recorder.offer(None, ("127.0.0.1", 8))
        self.assertGreaterEqual(self.recorder.status()["dropped_count"], 2)
        self.recorder._release_writer.set()
        self.recorder.stop()
        _, records, _meta = _read_capture(Path(self.recorder.status()["path"]))
        stored = [record.payload for record in records]
        self.assertIn(bytes(_packet(9, frame=3)), stored)
        self.assertTrue(any(record.source_host == "unknown" for record in records))

    def test_start_while_running_does_not_open_a_second_directory(self) -> None:
        self.recorder = _recorder(self.root)
        self.recorder.start()
        self.assertTrue(_wait(lambda: self.recorder.status()["path"] is not None))
        first = self.recorder.status()["path"]
        self.recorder.start()
        self.assertEqual(self.recorder.status()["path"], first)
        self.recorder.offer(_packet(9), ("127.0.0.1", 1))
        self.assertTrue(_wait(lambda: str(self.recorder.status()["path"]).endswith(f"_{UID_A}")))
        renamed = self.recorder.status()["path"]
        self.recorder.stop()
        self.assertEqual(self.recorder.status()["path"], renamed)
        self.recorder.start()
        self.recorder.offer(_packet(14, frame=2), ("127.0.0.1", 1))
        self.assertTrue(_wait(lambda: self.recorder.status()["record_count"] >= 1))
        self.recorder.stop()
        second = self.recorder.status()["path"]
        self.assertNotEqual(renamed, second)
        _, first_records, _meta = _read_capture(Path(renamed))
        _, second_records, _meta = _read_capture(Path(second))
        self.assertEqual(first_records[0].payload, _packet(9))
        self.assertEqual(second_records[0].payload, _packet(14, frame=2))

    def test_environment_defaults_and_overrides(self) -> None:
        self.assertFalse(recording_enabled_from_env({}))
        self.assertFalse(recording_enabled_from_env({"F1_UDP_RECORD": "0"}))
        self.assertTrue(recording_enabled_from_env({"F1_UDP_RECORD": "1"}))
        self.assertTrue(recording_enabled_from_env({"F1_UDP_RECORD": " YES "}))
        self.assertEqual(recordings_root_from_env({}), Path("recordings"))
        self.assertEqual(recordings_root_from_env({"F1_RECORDINGS_DIR": str(self.root)}), self.root)
        with mock.patch.dict(
            os.environ,
            {
                "F1_RECORDINGS_DIR": str(self.root),
                "F1_UDP_RECORD_QUEUE_MAX": "4",
                "F1_UDP_RECORD_MAX_FILE_BYTES": "0",
                "F1_UDP_RECORD_MAX_RECORDING_BYTES": "100",
                "F1_UDP_RECORD_MAX_DURATION_S": "1.5",
                "F1_UDP_RECORD_FLUSH_S": "0.2",
            },
        ):
            recorder = recorder_from_env("0.0.0.0", 20777)
        self.assertEqual(recorder._queue_max, 4)
        self.assertIsNone(recorder._max_file_bytes)
        self.assertEqual(recorder._max_recording_bytes, 100)
        self.assertEqual(recorder._max_duration_ns, 1_500_000_000)
        self.assertEqual(recorder._flush_interval_s, 0.2)
        self.assertEqual(recorder._root_override, self.root)
        plain = CaptureRecorder("127.0.0.1", 1, root=self.root)
        self.assertEqual(plain._max_file_bytes, DEFAULT_MAX_FILE_BYTES)
        self.assertEqual(plain._max_recording_bytes, DEFAULT_MAX_RECORDING_BYTES)
        self.assertEqual(idle_status()["state"], "idle")


class OfferOverheadTests(unittest.TestCase):
    def test_offer_overhead_is_within_a_generous_bound(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        recorder = _recorder(Path(tmp.name), queue_max=20_000)
        self.addCleanup(lambda: (recorder._release_writer.set(), recorder.stop(timeout=30.0)))
        recorder._release_writer.clear()
        recorder.start()
        payload = _packet(6, frame=1)
        address = ("127.0.0.1", 50000)
        for _ in range(400):
            recorder.offer(payload, address)
        iterations = 4000
        baseline_started = time.perf_counter_ns()
        for _ in range(iterations):
            time.time_ns()
            time.monotonic_ns()
        baseline_ns = (time.perf_counter_ns() - baseline_started) / iterations
        started = time.perf_counter_ns()
        for _ in range(iterations):
            recorder.offer(payload, address)
        per_ns = (time.perf_counter_ns() - started) / iterations
        print(
            f"MEASURED offer_ns_per_call={per_ns:.1f} "
            f"baseline_clock_ns={baseline_ns:.1f} "
            f"overhead_ns={per_ns - baseline_ns:.1f} "
            f"iterations={iterations}"
        )
        self.assertLess(per_ns, _OFFER_BOUND_NS)
        self.assertEqual(recorder.status()["dropped_count"], 0)
        recorder._release_writer.set()


class UdpListenerTapTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.listener: UdpTelemetryListener | None = None
        self.recorder: CaptureRecorder | None = None
        self.sender: socket.socket | None = None
        self.addCleanup(self._shutdown)

    def _shutdown(self) -> None:
        if self.listener is not None:
            self.listener.stop()
        if self.recorder is not None:
            self.recorder._release_writer.set()
            self.recorder.stop(timeout=10.0)
        if self.sender is not None:
            self.sender.close()
        self._tmp.cleanup()

    def _listen(self, recorder: object | None, port: int | None = None) -> int:
        if self.listener is not None:
            self.listener.stop()
        if self.sender is not None:
            self.sender.close()
            self.sender = None
        bound = _free_udp_port() if port is None else port
        self.listener = UdpTelemetryListener(
            TelemetryState(),
            host="127.0.0.1",
            port=bound,
            pg_sink=None,
            mysql_sink=None,
            recorder=recorder,
        )
        self.listener.start()
        self.assertTrue(
            _wait(
                lambda: bool(self.listener.get_status()["listening"])
                or self.listener.get_status()["bind_error"] is not None
            )
        )
        status = self.listener.get_status()
        self.assertIsNone(status["bind_error"])
        self.assertTrue(status["listening"])
        self.sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sender.bind(("127.0.0.1", 0))
        return bound

    def _send(self, port: int, payloads: list[bytes]) -> None:
        assert self.sender is not None
        for payload in payloads:
            self.sender.sendto(payload, ("127.0.0.1", port))
            time.sleep(0.002)

    def test_listener_round_trip_includes_ids_the_parser_drops(self) -> None:
        port = _free_udp_port()
        self.recorder = CaptureRecorder(
            "127.0.0.1",
            port,
            root=self.root,
            max_file_bytes=None,
            max_recording_bytes=None,
            flush_interval_s=0.05,
        )
        self.recorder.start()
        self._listen(self.recorder, port)
        payloads = [
            bytes([0, 0, 0, 0, 0, 0, 14]),
            _packet(9, UID_A, frame=1),
            _packet(14, UID_A, frame=2),
            _packet(99, UID_A, frame=3),
            b"",
            b"\xab",
            _event(UID_B, frame=7),
            _packet(9, UID_A, frame=8),
        ]
        before_unix = time.time_ns()
        before_mono = time.monotonic_ns()
        self._send(port, payloads)
        after_unix = time.time_ns()
        after_mono = time.monotonic_ns()
        self.assertTrue(_wait(lambda: self.listener.get_status()["packet_count"] >= len(payloads)))
        listener_status = self.listener.get_status()
        self.listener.stop()
        self.listener = None
        self.recorder.stop()
        status = self.recorder.status()
        self.assertEqual(status["record_count"], len(payloads))
        self.assertEqual(status["dropped_count"], 0)
        directory = Path(status["path"])
        self.assertTrue(directory.name.endswith(f"_{UID_A}"))
        header, records, meta = _read_capture(directory)
        self.assertEqual([record.payload for record in records], payloads)
        self.assertEqual(header.to_dict(), meta.to_dict())
        source = self.sender.getsockname()
        for previous, record in zip(records, records[1:]):
            self.assertLessEqual(previous.recv_monotonic_ns, record.recv_monotonic_ns)
        for record in records:
            self.assertEqual(record.source_address, (source[0], source[1]))
            self.assertGreaterEqual(record.recv_unix_ns, before_unix)
            self.assertLessEqual(record.recv_unix_ns, after_unix + 1_000_000_000)
            self.assertGreaterEqual(record.recv_monotonic_ns, before_mono)
            self.assertLessEqual(record.recv_monotonic_ns, after_mono + 1_000_000_000)
        self.assertEqual(meta.packet_id_counts[9], 2)
        self.assertEqual(meta.packet_id_counts[14], 2)
        self.assertEqual(meta.packet_id_counts[99], 1)
        self.assertEqual(meta.session_uids, (UID_A, UID_B))
        self.assertEqual(meta.packet_format, 2026)
        self.assertEqual(listener_status["packet_count"], len(payloads))
        self.assertGreaterEqual(listener_status["parsed_count"], 1)

    def test_disabled_recorder_matches_today_and_a_raising_tap_cannot_stop_ingestion(self) -> None:
        port = self._listen(None)
        self._send(port, [_event(UID_A), _packet(9), b"\x01"])
        self.assertTrue(_wait(lambda: self.listener.get_status()["packet_count"] >= 3))
        disabled = self.listener.get_status()
        self.assertGreaterEqual(disabled["parsed_count"], 1)
        self.assertEqual(disabled["packet_count"], 3)
        self.assertEqual(list(self.root.iterdir()), [])
        self.listener.stop()
        self.listener = None

        class Boom:
            def offer(self, _payload: bytes, _address: object) -> None:
                raise RuntimeError("tap failed")

        port = self._listen(Boom())
        self._send(port, [_event(UID_A), _packet(14), _packet(99)])
        self.assertTrue(_wait(lambda: self.listener.get_status()["packet_count"] >= 3))
        status = self.listener.get_status()
        self.assertGreaterEqual(status["parsed_count"], 1)
        self.assertEqual(status["packet_count"], disabled["packet_count"])
        self.assertTrue(status["listening"])

    def test_listener_keeps_running_after_a_disk_error(self) -> None:
        port = _free_udp_port()
        self.recorder = CaptureRecorder(
            "127.0.0.1",
            port,
            root=self.root,
            max_file_bytes=None,
            max_recording_bytes=None,
            flush_interval_s=0.05,
        )
        with self.assertLogs("telemetry.replay.capture", level="ERROR") as logs:
            with mock.patch(
                "telemetry.replay.capture.write_record",
                side_effect=OSError("disk write failed"),
            ):
                self.recorder.start()
                self._listen(self.recorder, port)
                self._send(port, [_packet(9), _packet(14)])
                self.assertTrue(_wait(lambda: self.recorder.status()["state"] == "error"))
                self._send(port, [_event(UID_A), _packet(99)])
                self.assertTrue(_wait(lambda: self.listener.get_status()["packet_count"] >= 4))
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(self.recorder.status()["state"], "error")
        self.assertGreaterEqual(self.listener.get_status()["parsed_count"], 1)
        self.assertTrue(self.listener.get_status()["listening"])

    def test_full_capture_queue_does_not_stall_the_listener(self) -> None:
        port = _free_udp_port()
        self.recorder = CaptureRecorder(
            "127.0.0.1",
            port,
            root=self.root,
            queue_max=2,
            max_file_bytes=None,
            max_recording_bytes=None,
        )
        self.recorder._release_writer.clear()
        self.recorder.start()
        self._listen(self.recorder, port)
        started = time.perf_counter()
        assert self.sender is not None
        for frame in range(30):
            self.sender.sendto(_packet(9, frame=frame), ("127.0.0.1", port))
        self.assertTrue(_wait(lambda: self.listener.get_status()["packet_count"] >= 30, timeout=2.0))
        self.assertLess(time.perf_counter() - started, 1.5)
        self.assertGreaterEqual(self.recorder.status()["dropped_count"], 28)
        self.recorder._release_writer.set()
        self.listener.stop()
        self.listener = None
        self.recorder.stop()
        _, records, _meta = _read_capture(Path(self.recorder.status()["path"]))
        self.assertEqual(len(records), 2)
        self.assertEqual([_frame(record.payload) for record in records], [28, 29])


class RecordingEndpointTests(unittest.TestCase):
    def test_startup_shutdown_and_http_controls(self) -> None:
        main = _load_main()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        previous = main.udp_recorder
        self.addCleanup(lambda: self._reset_main(main, previous))

        listener = mock.Mock()
        listener.get_status.return_value = {"host": "127.0.0.1", "port": 9999}
        order: list[str] = []
        recorder = mock.Mock()
        recorder.start.side_effect = lambda: order.append("recorder")
        listener.start.side_effect = lambda: order.append("listener")
        with mock.patch.dict(os.environ, {"F1_UDP_RECORD": "0"}):
            with mock.patch.object(main, "udp_listener", listener):
                main.udp_recorder = None
                asyncio.run(main.on_startup())
        listener.start.assert_called_once()
        listener.set_recorder.assert_not_called()
        self.assertEqual(order, ["listener"])

        order.clear()
        listener.reset_mock()
        with mock.patch.dict(os.environ, {"F1_UDP_RECORD": "1"}):
            with (
                mock.patch.object(main, "udp_listener", listener),
                mock.patch.object(main, "recorder_from_env", return_value=recorder) as factory,
            ):
                main.udp_recorder = None
                asyncio.run(main.on_startup())
                factory.assert_called_once_with("127.0.0.1", 9999)
        self.assertEqual(order, ["recorder", "listener"])
        listener.set_recorder.assert_called_once_with(recorder)

        stop_order: list[object] = []
        shutdown_listener = mock.Mock()
        shutdown_listener.stop.side_effect = lambda: stop_order.append("listener")
        shutdown_recorder = mock.Mock()
        shutdown_recorder.stop.side_effect = lambda timeout=5.0: stop_order.append(("recorder", timeout))
        with (
            mock.patch.object(main, "udp_listener", shutdown_listener),
            mock.patch.object(main, "mysql_sink", None),
            mock.patch.object(main, "pg_sink", None),
            mock.patch.object(main, "close_pool") as close_pool,
        ):
            main.udp_recorder = shutdown_recorder
            asyncio.run(main.on_shutdown())
        self.assertEqual(stop_order, ["listener", ("recorder", 10.0)])
        close_pool.assert_called_once()

        with mock.patch.dict(
            os.environ,
            {"F1_RECORDINGS_DIR": tmp.name, "F1_UDP_RECORD": "0"},
        ):
            main.udp_listener.set_recorder(None)
            main.udp_recorder = None
            idle = asyncio.run(main.api_recording_status())
            self.assertEqual(idle["state"], "idle")
            self.assertIsNone(idle["path"])
            for key in ("record_count", "dropped_count", "bytes_written", "state", "path"):
                self.assertIn(key, idle)
            stopped = asyncio.run(main.api_recording_stop())
            self.assertEqual(stopped["state"], "idle")
            started = asyncio.run(main.api_recording_start())
            self.assertEqual(started["state"], "recording")
            self.assertTrue(str(started["path"]).startswith(tmp.name))
            main.udp_recorder.offer(_packet(9, UID_A, frame=1), ("127.0.0.1", 40000))
            self.assertTrue(
                _wait(lambda: str(main.udp_recorder.status()["path"]).endswith(f"_{UID_A}"))
            )
            renamed = main.udp_recorder.status()["path"]
            again = asyncio.run(main.api_recording_start())
            self.assertEqual(again["path"], renamed)
            self.assertNotEqual(again["path"], started["path"])
            finished = asyncio.run(main.api_recording_stop())
        self.assertEqual(finished["state"], "stopped")
        self.assertEqual(finished["record_count"], 1)
        self.assertEqual(finished["dropped_count"], 0)
        self.assertGreater(finished["bytes_written"], 0)
        self.assertTrue(str(finished["path"]).endswith(f"_{UID_A}"))
        _header, records, meta = _read_capture(Path(finished["path"]))
        self.assertEqual(records[0].payload, _packet(9, UID_A, frame=1))
        self.assertEqual(meta.record_count, 1)
        self.assertFalse(meta.synthetic)

    def _reset_main(self, main, previous) -> None:
        if main.udp_recorder is not None and main.udp_recorder is not previous:
            main.udp_recorder.stop(timeout=5.0)
        main.udp_listener.set_recorder(None)
        main.udp_recorder = previous


if __name__ == "__main__":
    unittest.main()
