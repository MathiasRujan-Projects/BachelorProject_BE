"""Regression tests for Wave 3 replay tooling fixes (harness, loader, reconstruct)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.parser import TRACK_ID_TO_NAME, parse_f1_packet  # noqa: E402
from telemetry.replay.processed import _track_name_for_export  # noqa: E402
from telemetry.replay import assertions as _assertions  # noqa: E402,F401
from telemetry.replay.contract import (  # noqa: E402
    Fidelity,
    ReplayReport,
    Scenario,
    get_assertion,
    iter_records,
    read_header,
)
from telemetry.replay.harness import run_scenario  # noqa: E402
from telemetry.replay.processed import (  # noqa: E402
    REAL_PROCESSED_FIXTURE_KIND,
    REAL_PROCESSED_LABEL,
    ProcessedSource,
    _TRACK_IDS,
    load_processed,
    real_processed_fixture_to_source,
    telemetry_for_row,
)
from telemetry.replay.reconstruct import reconstruct_capture  # noqa: E402
from tests.replay import real_processed  # noqa: E402


class SandboxIsolationTests(unittest.TestCase):
    def test_second_run_into_same_out_does_not_accumulate_radio(self) -> None:
        scenario = Scenario.load(BACKEND / "tests/replay/scenarios/s1_austria_red_flag.json")
        out = Path(tempfile.mkdtemp())
        first = run_scenario(scenario, out)
        second = run_scenario(scenario, out)
        played_first = [e for e in first.radio_events if e.outcome in ("queued", "played")]
        played_second = [e for e in second.radio_events if e.outcome in ("queued", "played")]
        self.assertEqual(len(played_first), len(played_second))
        assert_fn = get_assertion("no_duplicate_radio_playback")
        self.assertTrue(assert_fn(second, scenario).passed)


class WindowedProgressTests(unittest.TestCase):
    def test_direct_load_does_not_report_pre_window_skips(self) -> None:
        fixture_path = BACKEND / "tests/replay/real/madrid_-401192628050706849_l36-46.json"
        scenario = Scenario.load(BACKEND / "tests/replay/real_scenarios/r3_madrid_safety_car_real.json")
        scenario = Scenario.from_dict(
            {
                **scenario.to_dict(),
                "id": "r3_madrid_direct",
                "source_path": str(fixture_path.relative_to(BACKEND)),
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            report = run_scenario(scenario, tmp)
        skipped = [
            int(row["lap"])
            for row in report.session_transitions
            if row.get("kind") == "lap_skipped" and row.get("lap") is not None
        ]
        self.assertFalse(any(lap < 36 for lap in skipped), f"unexpected pre-window skips: {skipped}")


class CatchUpLapTests(unittest.TestCase):
    def test_madrid_window_reports_lap_42_decided(self) -> None:
        fixture = real_processed.load_fixture(BACKEND / "tests/replay/real/madrid_-401192628050706849_l36-46.json")
        scenario, _ = real_processed.load_real_scenario(
            BACKEND / "tests/replay/real_scenarios/r3_madrid_safety_car_real.json"
        )
        with tempfile.TemporaryDirectory() as tmp:
            with real_processed.patched_loader(real_processed.to_source(fixture)):
                report = run_scenario(Scenario.from_dict(scenario), tmp)
        laps = [lap.lap for lap in report.laps_processed]
        self.assertIn(42, laps)


class ExportTrackNameTests(unittest.TestCase):
    def test_parser_track_table_covers_export_ids(self) -> None:
        imola_id = next(k for k, v in TRACK_ID_TO_NAME.items() if v == "Imola")
        self.assertEqual(_track_name_for_export({"track_id": imola_id}), "Imola")


class TrackIdMappingTests(unittest.TestCase):
    def test_madrid_maps_to_42_not_miami(self) -> None:
        self.assertEqual(_TRACK_IDS["Madrid"], 42)
        row = {"session_uid": 1, "vehicle_idx": 0, "lap_number": 1, "track": "Madrid"}
        poll = telemetry_for_row(row, total_laps=50)
        self.assertEqual(poll["session"]["track_id"], 42)


class ExportLoaderTests(unittest.TestCase):
    def test_real_fixture_round_trips_through_load_processed(self) -> None:
        path = BACKEND / "tests/replay/real/madrid_-401192628050706849_l36-46.json"
        source = load_processed(path)
        self.assertIsInstance(source, ProcessedSource)
        self.assertEqual(source.label, REAL_PROCESSED_LABEL)
        self.assertGreater(source.laps_in_file, 0)


class ReconstructEventTests(unittest.TestCase):
    def test_lgot_event_is_written_and_parsed(self) -> None:
        rows = [
            {
                "kind": "session",
                "session_time": 1.0,
                "session_type": 15,
                "total_laps": 10,
                "track_id": 17,
            },
            {"kind": "event", "event_type": "RDFL", "session_time": 5.0},
            {"kind": "event", "event_type": "LGOT", "session_time": 20.0},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            capture = Path(tmp) / "austria.f1udp"
            reconstruct_capture(rows, capture, session_uid=99, track="Austria", created_utc="2026-11-14T12:00:00Z")
            with capture.open("rb") as handle:
                read_header(handle)
                codes: list[str] = []
                for record in iter_records(handle):
                    parsed = parse_f1_packet(record.payload)
                    event = parsed.get("events")
                    if isinstance(event, dict) and event.get("event_type"):
                        codes.append(str(event["event_type"]))
            self.assertEqual(codes, ["RDFL", "LGOT"])


class DuplicateRadioAssertionTests(unittest.TestCase):
    def test_replayed_logical_radio_fails_even_with_distinct_event_ids(self) -> None:
        def _scenario() -> Scenario:
            return Scenario(
                id="unit",
                description="sandbox replay",
                fidelity=Fidelity.PROCESSED,
                source_path="unit.json",
                pace="flat",
                speed=1,
                expected={},
                tags=(),
            )

        report = ReplayReport(
            scenario_id="unit",
            fidelity=Fidelity.PROCESSED,
            started_unix_ns=0,
            duration_s=0.0,
            packets_sent=0,
            packets_parsed=0,
            radio_events=(),
            session_transitions=(
                {
                    "kind": "radio_timing",
                    "code": "track:red_flag",
                    "lap": 17,
                    "outcome": "queued",
                    "event_id": "a",
                },
                {
                    "kind": "radio_timing",
                    "code": "track:red_flag",
                    "lap": 17,
                    "outcome": "queued",
                    "event_id": "b",
                },
            ),
        )
        result = get_assertion("no_duplicate_radio_playback")(report, _scenario())
        self.assertFalse(result.passed)


if __name__ == "__main__":
    unittest.main()