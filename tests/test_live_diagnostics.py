"""Live validation logs: Motion Ex offset check and one JSON object per completed lap."""
from __future__ import annotations

import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.live_diagnostics import (  # noqa: E402
    JsonlLog,
    MotionExProbe,
    build_lap_record,
    inspect_motion_ex,
)
from telemetry.live_race_engineer import LiveOrchestrator, MemoryLapSource, MemoryProgress  # noqa: E402
from telemetry.parser import HEADER_FORMAT, PUBLISHED_F1_26_MOTION_EX_BYTES  # noqa: E402
from telemetry.setup_advisor import SetupAdvisor  # noqa: E402
from telemetry.state import TelemetryState  # noqa: E402
from tests.test_live_race_engineer import _s  # noqa: E402


def _packet(speed, slip, angle, *, payload_len: int = 244, uid: int = 99) -> bytes:
    payload = bytearray(payload_len)
    if payload_len >= 96:
        struct.pack_into("<4f", payload, 48, *speed)
        struct.pack_into("<4f", payload, 64, *slip)
        struct.pack_into("<4f", payload, 80, *angle)
    header = struct.pack(HEADER_FORMAT, 2026, 26, 1, 0, 1, 13, uid, 12.5, 7, 8, 0, 255)
    return header + bytes(payload)


class MotionExTests(unittest.TestCase):
    def test_published_size_and_plausible_slip(self) -> None:
        packet = _packet((42.0, 42.2, 41.5, 41.8), (0.04, 0.05, 0.01, 0.01), (0.02, 0.02, 0.08, 0.07))
        self.assertEqual(len(packet), PUBLISHED_F1_26_MOTION_EX_BYTES)
        row = inspect_motion_ex(packet, float_scan=True)
        self.assertEqual(row["packet_bytes"], 273)
        self.assertEqual(row["size_status"], "matches_published_f1_26_spec")
        self.assertEqual(row["validity"], "plausible")
        self.assertEqual(row["offset_status"], "assumed_wheel_speed_offset_matches")
        self.assertEqual(row["slip_ratio"], [0.04, 0.05, 0.01, 0.01])
        self.assertEqual(row["parser_offsets_assumed"]["slip_ratio"], 64)
        self.assertTrue(any(g["rel"] == 48 and g["kind"] == "wheel_speed_like" for g in row["float_groups"]))

    def test_wrong_offset_is_flagged_not_trusted(self) -> None:
        packet = _packet((0.01, 0.01, 0.02, 0.0), (40.0, 41.0, 39.0, 42.0), (0.01, 0.01, 0.01, 0.01))
        row = inspect_motion_ex(packet, float_scan=True)
        self.assertEqual(row["offset_status"], "assumed_wheel_speed_offset_does_not_match")
        self.assertEqual(row["likely_wheel_speed_rel"], 64)
        self.assertEqual(row["validity"], "implausible")
        self.assertIn("wrong bytes", row["layout_note"])

    def test_short_and_stationary(self) -> None:
        self.assertEqual(inspect_motion_ex(b"\x00" * 20)["validity"], "short")
        still = _packet((0.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 0.0))
        self.assertEqual(inspect_motion_ex(still)["validity"], "stationary")
        self.assertIn("not_checked", inspect_motion_ex(still)["offset_status"])

    def test_probe_does_not_write_every_packet(self) -> None:
        clock = {"t": 1000.0}

        def now() -> float:
            return clock["t"]

        with tempfile.TemporaryDirectory() as tmp:
            probe = MotionExProbe(JsonlLog(Path(tmp)), sample_s=30.0, clock=now)
            packet = _packet((30.0, 30.0, 30.0, 30.0), (0.02, 0.02, 0.0, 0.0), (0.01, 0.01, 0.03, 0.03))
            for _ in range(50):
                clock["t"] += 0.05
                probe.observe(packet)
            path = Path(tmp) / "session_99" / "motion_ex.jsonl"
            lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(lines[0]["kind"], "meta")
            samples = [row for row in lines if row["kind"] == "motion_ex"]
            self.assertEqual(len(samples), 1)
            self.assertEqual(samples[0]["packets_so_far"], 1)
            self.assertIn("float_groups", samples[0])
            clock["t"] += 30
            probe.observe(packet)
            lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
            samples = [row for row in lines if row["kind"] == "motion_ex"]
            self.assertEqual(len(samples), 2)
            self.assertNotIn("float_groups", samples[1])
            self.assertEqual(samples[1]["validity_counts"]["plausible"], 51)
            summary = probe.summary()
            self.assertEqual(summary["packets"], 51)
            self.assertEqual(summary["last_packet_bytes"], 273)

    def test_state_exposes_the_summary_not_every_sample(self) -> None:
        st = TelemetryState()
        st.note_motion_ex({"packets": 4, "last_validity": "plausible", "last_slip_ratio": [0.1, 0.1, 0.0, 0.0]})
        latest = st.get_latest()
        self.assertEqual(latest["motion_ex"]["packets"], 4)
        self.assertIn("setup_evidence", latest)


class LapLogTests(unittest.TestCase):
    def test_record_states_why_and_provenance(self) -> None:
        current = _s(16, compound_at_start=17, tyre_age_at_start=11, lap_in_stint=12, wear_delta_avg=1.8)
        strategy = {
            "available": True,
            "plan": "lap 20 C3",
            "stops": [{"lap": 20, "compound_name": "C3"}],
            "box_this_lap": False,
            "box_now_vs_stay_s": 1.4,
            "call": "STAY_OUT",
            "call_reason": "in_or_before_window",
            "pit_window": {"first_lap": 18, "last_lap": 22},
            "target_lap": 20,
            "box_threshold_s": 1.31,
            "box_threshold_source": "calibrated",
            "delay_cost_s": 0.4,
            "rejoin": {"rejoin_expected": 6, "rejoin_worst": 9},
            "inputs": {"pit_loss": "learned", "degradation": "learned", "wear_cliff": "assumption", "set_wear": "telemetry"},
            "pit_loss": {"pit_loss_ms": 21500, "source": "pit_loss_v1", "reliability": "high", "n_stops": 4},
        }
        decision = {
            "action": "STAY_OUT",
            "reason": "strategy: stay",
            "box_source": "phase5_strategy_sim",
            "confidence": 0.6,
            "predictions": {"next_wear_delta": 1.9},
        }
        record = build_lap_record(
            current=current,
            decision=decision,
            strategy=strategy,
            strategy_state={"slope_ms_per_lap": 80.0, "wear_rate_pct": 1.7},
            setup_trace={"skip": "no persistent signal"},
            telemetry={"motion_ex": {"packets": 10, "last_validity": "plausible"}, "setup_evidence": {"n": 40}},
        )
        self.assertEqual(record["lap"], 16)
        self.assertEqual(record["stint"]["lap_in_stint"], 12)
        from telemetry.live_diagnostics import one_line

        line = one_line(record)
        self.assertIn("stint 1 ", line)
        self.assertIn("lap_in_stint 12", line)
        self.assertEqual(record["compound"]["tyre_age"], 11)
        self.assertEqual(record["degradation"]["phase4_source"], "learned")
        self.assertEqual(record["degradation"]["observed_source"], "telemetry")
        self.assertEqual(record["pit_loss"]["provenance"], "learned")
        self.assertEqual(record["pit_loss"]["seconds"], 21.5)
        self.assertEqual(record["strategy"]["recommended_compound"], "C3")
        self.assertEqual(record["strategy"]["box_now_vs_stay_s"], 1.4)
        self.assertEqual(record["strategy"]["box_threshold_s"], 1.31)
        self.assertEqual(record["strategy"]["rejoin"]["rejoin_expected"], 6)
        self.assertIn("learned", record["why"]["strategy"])
        self.assertIn("assumption", record["why"]["strategy"])
        self.assertIn("no persistent signal", record["why"]["setup"])
        self.assertEqual(record["motion_ex"]["last_validity"], "plausible")
        with tempfile.TemporaryDirectory() as tmp:
            path = JsonlLog(Path(tmp)).append(current.session_uid, "laps.jsonl", record)
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[0]["kind"], "meta")
            self.assertEqual(rows[1]["kind"], "lap")
            self.assertIn("learned", rows[0]["legend"])

    def test_completed_lap_writes_jsonl_without_extra_strategy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snaps = [_s(12), _s(13)]
            src = MemoryLapSource(snaps, session_uid=99, vehicle_idx=21)
            orch = LiveOrchestrator(source=src, progress=MemoryProgress(), bundle=None, emit=False)
            orch.diag_log = JsonlLog(Path(tmp))
            orch.progress.set(99, 21, 12)
            src.complete(12)
            src.complete(13)
            out = orch.tick()
            self.assertEqual([r.lap_number for r in out], [13])
            path = Path(tmp) / "session_99" / "laps.jsonl"
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            lap = rows[-1]
            self.assertEqual(lap["lap"], 13)
            self.assertIn("Strategy unavailable", lap["why"]["strategy"])
            self.assertEqual(lap["degradation"]["phase4_source"], "unavailable")


class SetupTraceTests(unittest.TestCase):
    def test_skip_is_recorded(self) -> None:
        adv = SetupAdvisor()
        self.assertIsNone(adv.recommend({"session_uid": 1, "setup_evidence": {"has_wheel": False}}, lap=4))
        self.assertEqual(adv.last_trace["skip"], "no_wheel_slip")
        self.assertIsNone(adv.recommend(None, lap=4))
        self.assertEqual(adv.last_trace["skip"], "no_telemetry")


if __name__ == "__main__":
    unittest.main()
