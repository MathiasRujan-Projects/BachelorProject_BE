"""Harness runs. Full 66-lap races stay behind F1_REPLAY_SLOW."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.replay.contract import ReplayReport, Scenario  # noqa: E402
from telemetry.replay.harness import run_all, run_scenario  # noqa: E402
from telemetry.replay.report import comparable  # noqa: E402

SCENARIOS = BACKEND / "tests" / "replay" / "scenarios"
BASELINES = BACKEND / "tests" / "replay" / "baselines"
SLOW = os.environ.get("F1_REPLAY_SLOW")


def _run(name: str):
    scenario = Scenario.load(SCENARIOS / name)
    out = Path(tempfile.mkdtemp())
    return run_scenario(scenario, out)


def _fails(report) -> list[tuple[str, str]]:
    return [(item.name, item.detail) for item in report.assertions if not item.passed]


def _matches_baseline(test: unittest.TestCase, report) -> None:
    stored = ReplayReport.from_json((BASELINES / f"{report.scenario_id}.json").read_text(encoding="utf-8"))
    test.assertEqual(comparable(report), comparable(stored))


class ProcessedHarnessTests(unittest.TestCase):
    def test_s1_passes_and_is_deterministic(self) -> None:
        first = _run("s1_austria_red_flag.json")
        second = _run("s1_austria_red_flag.json")
        self.assertEqual(_fails(first), [])
        self.assertEqual(comparable(first), comparable(second))
        self.assertEqual([lap.lap for lap in first.laps_processed], [14, 15, 16, 19, 20, 21])
        self.assertIn("phase5_simulate", first.components_bypassed)
        self.assertIn("socket", first.components_bypassed)
        self.assertIn("parser", first.components_bypassed)
        self.assertIn("decision_engine", first.components_exercised)
        codes = [event.code for event in first.radio_events if event.outcome == "queued"]
        self.assertEqual(codes.count("track:red_flag"), 1)
        self.assertEqual(first.talkback[0]["label"], "simulated interaction")
        self.assertEqual(first.talkback[0]["priority"], 20)
        self.assertFalse(first.talkback[0]["pit_action"])
        _matches_baseline(self, first)

    def test_s3_boxes_from_phase5_and_changes_compound(self) -> None:
        report = _run("s3_pit_stop.json")
        self.assertEqual(_fails(report), [])
        self.assertEqual(
            [lap.lap for lap in report.laps_processed if lap.action == "BOX"],
            [21, 22, 23, 24, 25, 26, 27],
        )
        by_lap = {
            row["lap"]: row
            for row in report.session_transitions
            if row.get("kind") == "lap_decision"
        }
        self.assertEqual(by_lap[28]["phase5_call"], "BOX")
        self.assertEqual(by_lap[28]["action"], "NOT_AVAILABLE")
        self.assertEqual(by_lap[28]["compound"], 17)
        self.assertEqual(by_lap[29]["compound"], 18)
        self.assertIn("phase5_simulate", report.components_exercised)
        self.assertNotIn("phase5_simulate", report.components_bypassed)
        for lap in (23, 24):
            queued = [
                row["code"]
                for row in report.session_transitions
                if row.get("kind") == "radio_timing"
                and row.get("lap") == lap
                and row.get("outcome") == "queued"
            ]
            self.assertNotIn("pit_window:staying_out", queued, f"lap {lap}")
        _matches_baseline(self, report)

    def test_s4_suppresses_close_racing_commentary(self) -> None:
        report = _run("s4_close_racing.json")
        self.assertEqual(_fails(report), [])
        suppressed = [
            row["lap"]
            for row in report.session_transitions
            if row.get("kind") == "lap_decision" and row.get("battle_suppressed")
        ]
        self.assertIn(6, suppressed)
        self.assertNotIn("BOX", [lap.action for lap in report.laps_processed])
        _matches_baseline(self, report)

    def test_s5_skips_without_an_exception(self) -> None:
        report = _run("s5_multi_circuit.json")
        self.assertEqual(_fails(report), [])
        reasons = [
            row.get("reason")
            for row in report.session_transitions
            if row.get("kind") == "skipped"
        ]
        self.assertIn("requires DB export or future raw recordings", reasons)
        self.assertEqual(report.exceptions, ())
        self.assertEqual(report.laps_processed, ())
        _matches_baseline(self, report)


class UdpHarnessTests(unittest.TestCase):
    def test_s6_parses_on_loopback_and_does_not_run_the_engineer(self) -> None:
        report = _run("s6_udp_smoke.json")
        self.assertEqual(_fails(report), [])
        self.assertEqual(report.packets_sent, 6)
        self.assertEqual(report.packets_parsed, 5)
        self.assertEqual(list(report.unknown_packet_ids), [99])
        self.assertIn("socket", report.components_exercised)
        self.assertIn("parser", report.components_exercised)
        self.assertIn("engineer_completed_lap", report.components_bypassed)
        created = [
            row
            for row in report.session_transitions
            if row.get("kind") == "lifecycle" and row.get("created") is True
        ]
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["to"], "live_confirmed")
        phases = [
            row.get("to")
            for row in report.session_transitions
            if row.get("kind") == "lifecycle"
        ]
        self.assertIn("ended", phases)
        laps = [
            row["lap"]
            for row in report.session_transitions
            if row.get("kind") == "lap_progress"
        ]
        self.assertEqual(laps, [1, 2])
        reason = " ".join(
            str(row.get("reason") or "")
            for row in report.session_transitions
            if row.get("kind") == "skipped"
        )
        self.assertIn("race_state", reason)
        self.assertIn("require_isolated_db", reason)
        self.assertEqual(report.exceptions, ())
        _matches_baseline(self, report)


class SelectionTests(unittest.TestCase):
    def test_an_empty_tag_list_runs_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reports = run_all(SCENARIOS, tmp, tags=[])
        self.assertEqual(reports, [])

    def test_red_flag_tag_runs_austria(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reports = run_all(SCENARIOS, tmp, tags=["red_flag"])
        self.assertEqual([report.scenario_id for report in reports], ["s1_austria_red_flag"])
        self.assertEqual(_fails(reports[0]), [])


@unittest.skipUnless(SLOW, "set F1_REPLAY_SLOW to replay the full synthetic race")
class SlowHarnessTests(unittest.TestCase):
    def test_s2_full_race_passes(self) -> None:
        report = _run("s2_barcelona_normal_full.json")
        self.assertEqual(_fails(report), [])
        self.assertEqual(len(report.laps_processed), 66)
        self.assertIn("phase5_simulate", report.components_exercised)
        warning = next(item for item in report.assertions if item.name == "repeated_box_without_pit")
        self.assertTrue(warning.passed)
        self.assertEqual(warning.severity, "warn")
        self.assertIn("41-60", warning.detail)
        box_queued_laps = sorted(
            int(row["lap"])
            for row in report.session_transitions
            if row.get("kind") == "radio_timing"
            and row.get("code") == "box"
            and row.get("outcome") == "queued"
        )
        self.assertEqual(box_queued_laps, [21, 23, 27, 41, 43, 47, 49])
        for lap in (23, 24, 25):
            queued = [
                row["code"]
                for row in report.session_transitions
                if row.get("kind") == "radio_timing"
                and row.get("lap") == lap
                and row.get("outcome") == "queued"
            ]
            self.assertNotIn("pit_window:staying_out", queued, f"lap {lap}")
        _matches_baseline(self, report)


if __name__ == "__main__":
    unittest.main()
