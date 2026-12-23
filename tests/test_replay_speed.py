"""Speed dependence. Real-time 1x and the multi-minute capture stay behind F1_REPLAY_SLOW.

10x does not validate the arbiter, the lease, audio_bus, or talkback PTT.
Those still read the wall clock. ReplayClock keeps one session second equal
to one clock second at 1x and at 10x, so lap decisions can match. Audio and
latency checks belong at 1x.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.replay.assertions import invariant_snapshot, speed_invariance  # noqa: E402
from telemetry.replay.clock import WALL_CLOCK_COMPONENTS  # noqa: E402
from telemetry.replay.contract import Fidelity, LapProcessed, RadioEvent, ReplayReport, Scenario  # noqa: E402
from telemetry.replay.harness import (  # noqa: E402
    FAST_SPEED_SESSION_S,
    SPEED_SESSION_S,
    run_scenario,
    run_udp_player,
    write_speed_capture,
)

SCENARIOS = BACKEND / "tests" / "replay" / "scenarios"
SLOW = os.environ.get("F1_REPLAY_SLOW")
UDP_SPEEDS = (1, 2, 5, 10, "max")


def _scenario() -> Scenario:
    return Scenario(
        id="speed_unit",
        description="synthetic speed comparison",
        fidelity=Fidelity.PROCESSED,
        source_path="unit.json",
        pace="session_time",
        speed=1,
    )


def _report(**kwargs) -> ReplayReport:
    base = dict(
        scenario_id="speed_unit",
        fidelity=Fidelity.PROCESSED,
        started_unix_ns=0,
        duration_s=0.0,
        packets_sent=0,
        packets_parsed=0,
    )
    base.update(kwargs)
    return ReplayReport(**base)


def _speed_row(report: ReplayReport) -> dict:
    for row in report.session_transitions:
        if row.get("kind") == "speed":
            return row
    raise AssertionError("missing speed measurement")


class InvarianceTests(unittest.TestCase):
    def test_latency_and_timing_do_not_count(self) -> None:
        left = _report(
            laps_processed=(LapProcessed(1, "STAY_OUT", "quiet"),),
            radio_events=(RadioEvent("evt_a", "quiet", 15, "queued"),),
            session_transitions=(
                {"kind": "lap_decision", "lap": 1, "action": "STAY_OUT", "latency_ms": 4.0},
                {"kind": "radio_timing", "code": "quiet", "lap": 1, "t_session": 1.0},
                {"kind": "speed", "requested_speed": 1, "effective_speed": 0.9},
            ),
            latency_ms={"count": 1, "min": 1.0, "max": 9.0, "mean": 4.0, "p50": 4.0, "p95": 9.0},
        )
        right = _report(
            laps_processed=(LapProcessed(1, "STAY_OUT", "quiet"),),
            radio_events=(RadioEvent("evt_a", "quiet", 15, "queued"),),
            session_transitions=(
                {"kind": "lap_decision", "lap": 1, "action": "STAY_OUT", "latency_ms": 80.0},
                {"kind": "radio_timing", "code": "quiet", "lap": 1, "t_session": 99.0},
                {"kind": "speed", "requested_speed": 10, "effective_speed": 7.0},
            ),
            latency_ms={"count": 1, "min": 2.0, "max": 80.0, "mean": 20.0, "p50": 20.0, "p95": 80.0},
        )
        self.assertEqual(invariant_snapshot(left), invariant_snapshot(right))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "other.json"
            path.write_text(right.to_json(), encoding="utf-8")
            result = speed_invariance(left, _scenario(), other_report=str(path))
        self.assertTrue(result.passed)
        self.assertEqual(result.severity, "info")

    def test_a_different_decision_fails(self) -> None:
        left = _report(laps_processed=(LapProcessed(16, "STAY_OUT", None),))
        right = _report(laps_processed=(LapProcessed(16, "BOX", "box"),))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "other.json"
            path.write_text(right.to_json(), encoding="utf-8")
            result = speed_invariance(left, _scenario(), other_report=str(path))
        self.assertFalse(result.passed)
        self.assertEqual(result.severity, "fail")

    def test_a_different_radio_event_fails(self) -> None:
        left = _report(radio_events=(RadioEvent("evt_a", "box", 40, "queued"),))
        right = _report(radio_events=(RadioEvent("evt_b", "box", 40, "queued"),))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "other.json"
            path.write_text(right.to_json(), encoding="utf-8")
            result = speed_invariance(left, _scenario(), other_report=str(path))
        self.assertFalse(result.passed)


class ProcessedClockTests(unittest.TestCase):
    def test_s1_s3_and_s4_match_at_1x_and_10x(self) -> None:
        names = (
            "s1_austria_red_flag.json",
            "s3_pit_stop.json",
            "s4_close_racing.json",
        )
        for name in names:
            scenario = Scenario.load(SCENARIOS / name)
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                slow = run_scenario(scenario, root / "x1", replay_speed=1)
                fast = run_scenario(scenario, root / "x10", replay_speed=10)
                result = speed_invariance(
                    slow,
                    scenario,
                    other_report=str(root / "x10" / "report.json"),
                )
            self.assertTrue(result.passed, f"{name}: {result.detail}")
            self.assertEqual(invariant_snapshot(slow), invariant_snapshot(fast), name)
            measurement = _speed_row(fast)
            self.assertEqual(measurement["requested_speed"], 10)
            self.assertEqual(measurement["clock"], "ReplayClock")
            self.assertEqual(list(measurement["wall_clock_components"]), list(WALL_CLOCK_COMPONENTS))
            self.assertIn("arbiter", measurement["timing_note"])


class UdpPlayerTests(unittest.TestCase):
    def test_short_capture_matches_at_10x_and_max(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            capture = write_speed_capture(root / "short.f1udp", session_s=FAST_SPEED_SESSION_S)
            ten = run_udp_player(capture, root / "x10", speed=10)
            fastest = run_udp_player(capture, root / "max", speed="max")
            result = speed_invariance(ten, _scenario(), other_report=str(root / "max" / "report.json"))
        self.assertTrue(result.passed, result.detail)
        self.assertEqual(ten.packets_parsed, ten.packets_sent)
        self.assertEqual(fastest.packets_parsed, fastest.packets_sent)
        self.assertEqual(_speed_row(ten)["drops"], 0)
        self.assertEqual(_speed_row(fastest)["drops"], 0)
        self.assertGreater(ten.packets_parsed, 0)
        self.assertIsNotNone(
            next(row.get("lap") for row in ten.session_transitions if row.get("kind") == "lap_progress")
        )


def _print_speed_table(rows: list[dict]) -> None:
    print("speed effective shortfall sent parsed drops final_lap phase")
    for row in rows:
        print(
            f"{row['requested']} {row['effective']} shortfall={row['shortfall']} "
            f"sent={row['sent']} parsed={row['parsed']} drops={row['drops']} "
            f"lap={row['lap']} phase={row['phase']}"
        )


@unittest.skipUnless(SLOW, "set F1_REPLAY_SLOW for the 1x and multi-minute UDP sweep")
class SlowUdpSpeedTests(unittest.TestCase):
    def test_three_minute_capture_at_1_2_5_10_and_max(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            capture = write_speed_capture(root / "three_minute.f1udp", session_s=SPEED_SESSION_S)
            reports = []
            rows = []
            for speed in UDP_SPEEDS:
                report = run_udp_player(capture, root / str(speed), speed=speed)
                reports.append(report)
                measured = _speed_row(report)
                lap = next(
                    (row.get("lap") for row in report.session_transitions if row.get("kind") == "lap_progress"),
                    None,
                )
                phase = next(
                    (row.get("to") for row in report.session_transitions if row.get("kind") == "lifecycle"),
                    None,
                )
                rows.append(
                    {
                        "requested": measured.get("requested_speed"),
                        "effective": measured.get("effective_speed"),
                        "shortfall": measured.get("speed_shortfall"),
                        "sent": measured.get("player_sent"),
                        "parsed": report.packets_parsed,
                        "drops": measured.get("drops"),
                        "lap": lap,
                        "phase": phase,
                        "snapshot": invariant_snapshot(report),
                    }
                )
        _print_speed_table(rows)
        baseline = rows[0]["snapshot"]
        for row in rows:
            if row["drops"] == 0:
                self.assertEqual(row["snapshot"], baseline, row["requested"])
            self.assertEqual(row["parsed"], row["snapshot"]["packets_parsed"])


if __name__ == "__main__":
    unittest.main()
