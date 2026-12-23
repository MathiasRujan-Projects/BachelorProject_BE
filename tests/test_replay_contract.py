"""Frozen UDP replay contract: file format, documents, registry and safety."""
from __future__ import annotations

import io
import json
import os
import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.parser import HEADER_FORMAT, PACKET_HEADER_SIZE  # noqa: E402
from telemetry.replay.contract import (  # noqa: E402
    CAPTURE_FILENAME,
    CLASS_EXPECTED_IMPROVEMENT,
    CLASS_REGRESSION,
    CLASS_UNEXPECTED_DIFFERENCE,
    GAME_YEAR_OFFSET,
    HEADER_SIZE,
    LIVE_UDP_PORT,
    METADATA_FILENAME,
    PACKET_ID_OFFSET,
    REPLAY_FORMAT_VERSION,
    RECORDING_LAYOUT,
    AssertionResult,
    CaptureMetadata,
    CaptureRecord,
    Fidelity,
    ReplayContractError,
    ReplayReport,
    ReplaySafetyError,
    Scenario,
    assert_safe_target,
    classify_change,
    compare_result,
    get_assertion,
    iter_records,
    read_header,
    read_packet_format,
    read_packet_id,
    recording_directory,
    register_assertion,
    require_isolated_db,
    write_header,
    write_record,
)

AUSTRIA_UID = 2700679692537707


def _header(packet_id: int) -> bytes:
    return struct.pack(HEADER_FORMAT, 2026, 26, 1, 0, 1, packet_id, AUSTRIA_UID, 12.5, 1, 1, 21, 255)


def _metadata(**overrides: object) -> CaptureMetadata:
    payload: dict[str, object] = {
        "created_utc": "2026-11-13T20:25:00Z",
        "host": "127.0.0.1",
        "port": 20778,
        "fidelity": Fidelity.RAW_UDP,
        "packet_format": 2026,
        "game_year": 26,
        "session_uids": (AUSTRIA_UID,),
        "packet_id_counts": {2: 1, 6: 1},
        "record_count": 2,
        "dropped_count": 0,
        "notes": "live bytes",
    }
    payload.update(overrides)
    return CaptureMetadata(**payload)  # type: ignore[arg-type]


def _scenario(**overrides: object) -> Scenario:
    payload: dict[str, object] = {
        "id": "austria_red_flag",
        "description": "Red-flag restart at the Red Bull Ring.",
        "fidelity": Fidelity.PROCESSED,
        "source_path": "tests/fixtures/austria_red_flag_recovery.json",
        "pace": "flat",
        "speed": 1.0,
        "session_uid": AUSTRIA_UID,
        "track": "Red Bull Ring",
        "expected": {"laps": [19, 20, 21]},
        "assertions": ({"name": "unique_lap_decisions", "params": {"session_uid": AUSTRIA_UID}},),
        "tags": ("red_flag", "pit"),
    }
    payload.update(overrides)
    return Scenario(**payload)  # type: ignore[arg-type]


def _report(**overrides: object) -> ReplayReport:
    payload: dict[str, object] = {
        "scenario_id": "austria_red_flag",
        "fidelity": Fidelity.PROCESSED,
        "code_sha": "2c0e538",
        "started_unix_ns": 1_700_000_000_000_000_000,
        "duration_s": 1.25,
        "packets_sent": 0,
        "packets_parsed": 0,
        "unknown_packet_ids": (14,),
        "laps_processed": ({"lap": 19, "action": "STAY_OUT", "radio_code": "BOX"},),
        "session_transitions": ({"lap": 17, "from_phase": "green", "to_phase": "red_flag"},),
        "radio_events": (
            {"event_id": "radio_19", "code": "BOX", "priority": 40, "outcome": "played"},
        ),
        "talkback": ({"event_id": "talk_1", "text": "stay out", "outcome": "played"},),
        "exceptions": (),
        "latency_ms": {"count": 2, "min": 1.0, "max": 4.0, "mean": 2.5, "p50": 2.0, "p95": 4.0},
        "queue_backlog_max": 3,
        "assertions": (
            AssertionResult("unique_lap_decisions", True, "one decision per lap", "info"),
        ),
        "components_exercised": ("engineer", "radio"),
        "components_bypassed": ("socket", "parser"),
    }
    payload.update(overrides)
    return ReplayReport(**payload)  # type: ignore[arg-type]


def _contract_assertion(report: ReplayReport, scenario: Scenario, **params: object) -> AssertionResult:
    return AssertionResult(
        "w3_contract_check",
        params.get("ok") is True and report.scenario_id == scenario.id,
        "registry round trip",
        "info",
    )


class CaptureFormatTests(unittest.TestCase):
    def test_header_offsets_match_parser(self) -> None:
        self.assertEqual(HEADER_SIZE, PACKET_HEADER_SIZE)
        payload = _header(7)
        self.assertEqual(read_packet_format(payload), 2026)
        self.assertEqual(read_packet_id(payload), 7)
        self.assertEqual(payload[PACKET_ID_OFFSET], 7)
        self.assertEqual(payload[GAME_YEAR_OFFSET], 26)
        self.assertIsNone(read_packet_format(b"\x00"))
        self.assertIsNone(read_packet_id(b"\x01\x02"))

    def test_record_and_metadata_round_trip(self) -> None:
        metadata = _metadata()
        records = [
            CaptureRecord(100, 10, "127.0.0.1", 50000, _header(2)),
            CaptureRecord(200, 20, "::1", 50001, b""),
        ]
        buf = io.BytesIO()
        write_header(buf, metadata)
        for record in records:
            write_record(buf, record)
        raw = buf.getvalue()
        self.assertTrue(raw.startswith(b"F1UDP\n"))
        first = records[0]
        host = first.source_host.encode("utf-8")
        marker = struct.pack("<qqH", first.recv_unix_ns, first.recv_monotonic_ns, len(host))
        self.assertIn(marker, raw)
        buf.seek(0)
        self.assertEqual(read_header(buf), metadata)
        self.assertEqual(list(iter_records(buf)), records)
        self.assertEqual(list(iter_records(buf)), [])
        self.assertEqual(CaptureMetadata.from_json(metadata.to_json()), metadata)
        self.assertEqual(metadata.capture_version, REPLAY_FORMAT_VERSION)
        self.assertFalse(metadata.synthetic)

    def test_reconstructed_capture_is_labelled_synthetic(self) -> None:
        metadata = _metadata(fidelity=Fidelity.RECONSTRUCTED_UDP, notes="synthetic rows")
        self.assertTrue(metadata.synthetic)
        restored = CaptureMetadata.from_json(metadata.to_json())
        self.assertEqual(restored, metadata)
        payload = json.loads(metadata.to_json())
        payload["synthetic"] = False
        with self.assertRaises(ReplayContractError):
            CaptureMetadata.from_json(payload)

    def test_truncated_record_and_bad_magic(self) -> None:
        buf = io.BytesIO(b"F1UDP\n")
        with self.assertRaises(ReplayContractError):
            read_header(buf)
        metadata = _metadata(record_count=1, packet_id_counts={2: 1})
        good = io.BytesIO()
        write_header(good, metadata)
        write_record(good, CaptureRecord(1, 2, "127.0.0.1", 9, b"abc"))
        chopped = io.BytesIO(good.getvalue()[:-2])
        read_header(chopped)
        with self.assertRaises(ReplayContractError):
            list(iter_records(chopped))
        with self.assertRaises(ReplayContractError):
            read_header(io.BytesIO(b"nope\n{}\n"))

    def test_recording_directory_layout(self) -> None:
        self.assertIn("capture.f1udp", RECORDING_LAYOUT)
        self.assertIn("meta.json", RECORDING_LAYOUT)
        self.assertEqual(CAPTURE_FILENAME, "capture.f1udp")
        self.assertEqual(METADATA_FILENAME, "meta.json")
        self.assertEqual(
            recording_directory("2026-11-13T21:25:00+01:00", AUSTRIA_UID),
            f"recordings/20261113_202500_{AUSTRIA_UID}",
        )
        self.assertEqual(
            recording_directory("2026-11-13T20:25:00Z", None),
            "recordings/20261113_202500_unknown",
        )
        gitignore = (BACKEND / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("recordings/", gitignore)

    def test_contract_module_is_stdlib_only(self) -> None:
        source = Path(sys.modules["telemetry.replay.contract"].__file__ or "").read_text(encoding="utf-8")
        self.assertNotIn("import telemetry", source)
        self.assertNotIn("import socket", source)
        self.assertNotIn("psycopg", source)


class ScenarioTests(unittest.TestCase):
    def test_json_round_trip_and_mode_alias(self) -> None:
        scenario = _scenario()
        self.assertEqual(scenario.mode, "processed")
        self.assertEqual(scenario.track, "Red Bull Ring")
        restored = Scenario.from_json(scenario.to_json())
        self.assertEqual(restored, scenario)
        payload = json.loads(scenario.to_json())
        payload.pop("fidelity")
        from_mode = Scenario.from_json(payload)
        self.assertEqual(from_mode.fidelity, Fidelity.PROCESSED)
        with tempfile_text(json.dumps(json.loads(scenario.to_json()))) as path:
            self.assertEqual(Scenario.load(path), scenario)

    def test_validation_rejects_bad_documents(self) -> None:
        good = json.loads(_scenario().to_json())
        cases = {
            "pace": {**good, "pace": "realtime"},
            "speed": {**good, "speed": 0},
            "tags": {**good, "tags": ["red_flag", "red_flag"]},
            "assertion": {**good, "assertions": [{"name": "unique_lap_decisions"}]},
            "disagree": {**good, "mode": "raw_udp"},
            "synthetic": {**good, "fidelity": "reconstructed_udp", "mode": "reconstructed_udp", "synthetic": False},
        }
        for name, payload in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(ReplayContractError):
                    Scenario.from_json(payload)
        with self.assertRaises(ReplayContractError):
            _scenario(id="laps/one")
        with self.assertRaises(ReplayContractError):
            _scenario(speed=float("nan"))


class ReportTests(unittest.TestCase):
    def test_json_round_trip(self) -> None:
        report = _report()
        self.assertFalse(report.synthetic)
        self.assertEqual(report.laps_processed[0].action, "STAY_OUT")
        self.assertEqual(report.radio_events[0].priority, 40)
        self.assertEqual(report.latency_ms.p95, 4.0)
        restored = ReplayReport.from_json(report.to_json())
        self.assertEqual(restored, report)
        self.assertEqual(restored.components_bypassed, ("socket", "parser"))

    def test_reconstructed_report_requires_synthetic_label(self) -> None:
        report = _report(fidelity=Fidelity.RECONSTRUCTED_UDP)
        self.assertTrue(report.synthetic)
        payload = json.loads(report.to_json())
        payload["synthetic"] = False
        with self.assertRaises(ReplayContractError):
            ReplayReport.from_json(payload)

    def test_severity_and_classification(self) -> None:
        with self.assertRaises(ReplayContractError):
            AssertionResult("name", False, "bad", "error")
        self.assertEqual(
            classify_change("packets_parsed", worse=True, expectations=["packets_parsed"]),
            CLASS_EXPECTED_IMPROVEMENT,
        )
        self.assertEqual(classify_change("assertions.unique.passed", worse=True), CLASS_REGRESSION)
        self.assertEqual(classify_change("latency_ms.p95"), CLASS_UNEXPECTED_DIFFERENCE)
        diff = compare_result(
            "austria_red_flag",
            (
                {
                    "path": "packets_parsed",
                    "classification": CLASS_EXPECTED_IMPROVEMENT,
                    "baseline": 10,
                    "new": 12,
                },
                {
                    "path": "assertions.unique.passed",
                    "classification": CLASS_REGRESSION,
                    "baseline": True,
                    "new": False,
                },
            ),
        )
        self.assertEqual(diff["expected_improvement"], ["packets_parsed"])
        self.assertEqual(diff["regression"], ["assertions.unique.passed"])
        self.assertEqual(diff["unexpected_difference"], [])
        self.assertEqual(diff["replay_format_version"], REPLAY_FORMAT_VERSION)


class RegistryTests(unittest.TestCase):
    def test_register_and_get(self) -> None:
        register_assertion("w3_contract_check")(_contract_assertion)
        register_assertion("w3_contract_check")(_contract_assertion)
        report = _report()
        scenario = _scenario()
        result = get_assertion("w3_contract_check")(report, scenario, ok=True)
        self.assertTrue(result.passed)
        self.assertEqual(result.severity, "info")

        def other(report: ReplayReport, scenario: Scenario, **params: object) -> AssertionResult:
            return result

        with self.assertRaises(ReplayContractError):
            register_assertion("w3_contract_check")(other)
        with self.assertRaises(KeyError):
            get_assertion("w3_contract_missing")


class SafetyTests(unittest.TestCase):
    def test_target_refuses_remote_host_and_live_port(self) -> None:
        assert_safe_target("127.0.0.1", 20778, False)
        assert_safe_target("localhost", 20778, False)
        assert_safe_target("::1", 20778, False)
        assert_safe_target("[::1]", 20778, False)
        assert_safe_target("127.0.0.2", LIVE_UDP_PORT, True)
        with self.assertRaises(ReplaySafetyError):
            assert_safe_target("192.168.0.8", 20778, False)
        with self.assertRaises(ReplaySafetyError):
            assert_safe_target("0.0.0.0", 20778, False)
        with self.assertRaises(ReplaySafetyError):
            assert_safe_target("127.0.0.1", LIVE_UDP_PORT, False)
        assert_safe_target("192.168.0.8", 20778, False, allow_remote=True)
        assert_safe_target("10.0.0.4", LIVE_UDP_PORT, True, allow_remote=True)
        with self.assertRaises(ReplaySafetyError):
            assert_safe_target("10.0.0.4", LIVE_UDP_PORT, True)
        with self.assertRaises(ReplayContractError):
            assert_safe_target("127.0.0.1", True, False)  # type: ignore[arg-type]

    def test_isolated_database(self) -> None:
        with mock.patch.dict(os.environ, {"F1_PG_ENABLED": "0", "F1_PG_DATABASE": "telemetry"}):
            require_isolated_db()
        with mock.patch.dict(os.environ, {"F1_PG_ENABLED": "false", "F1_PG_DATABASE": "telemetry"}):
            require_isolated_db()
        with mock.patch.dict(os.environ, {"F1_PG_ENABLED": "yes", "F1_PG_DATABASE": "telemetry_replay"}):
            require_isolated_db()
        for enabled, database in (("1", "telemetry"), ("true", " telemetry "), ("on", "")):
            with self.subTest(enabled=enabled, database=database):
                with mock.patch.dict(os.environ, {"F1_PG_ENABLED": enabled, "F1_PG_DATABASE": database}):
                    with self.assertRaises(ReplaySafetyError):
                        require_isolated_db()
        env = {key: value for key, value in os.environ.items() if key != "F1_PG_DATABASE"}
        env["F1_PG_ENABLED"] = "1"
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ReplaySafetyError):
                require_isolated_db()


class tempfile_text:
    def __init__(self, text: str) -> None:
        self._text = text
        self.path: Path | None = None

    def __enter__(self) -> Path:
        import tempfile

        handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False)
        try:
            handle.write(self._text)
            self.path = Path(handle.name)
        finally:
            handle.close()
        return self.path

    def __exit__(self, *exc: object) -> None:
        if self.path is not None:
            self.path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
