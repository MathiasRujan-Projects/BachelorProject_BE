"""Scenario files, the synthetic loader, and regression classification."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.replay.contract import (  # noqa: E402
    Fidelity,
    LapProcessed,
    RadioEvent,
    ReplayReport,
    Scenario,
)
from telemetry.replay.harness import compare  # noqa: E402
from telemetry.replay.processed import load_processed  # noqa: E402
from telemetry.replay.report import load_expectations  # noqa: E402

SCENARIOS = BACKEND / "tests" / "replay" / "scenarios"
EXPECTATIONS = BACKEND / "tests" / "replay" / "expectations"


def _report(**kwargs) -> ReplayReport:
    base = dict(
        scenario_id="cmp",
        fidelity=Fidelity.PROCESSED,
        started_unix_ns=0,
        duration_s=0.0,
        packets_sent=0,
        packets_parsed=0,
        latency_ms={"count": 1, "min": 1.0, "max": 1.0, "mean": 1.0, "p50": 1.0, "p95": 1.0},
        queue_backlog_max=0,
    )
    base.update(kwargs)
    return ReplayReport(**base)


class ScenarioFileTests(unittest.TestCase):
    def test_every_scenario_file_loads(self) -> None:
        paths = sorted(SCENARIOS.glob("*.json"))
        self.assertEqual(len(paths), 6)
        loaded = [Scenario.load(path) for path in paths]
        ids = [scenario.id for scenario in loaded]
        self.assertEqual(
            ids,
            [
                "s1_austria_red_flag",
                "s2_barcelona_normal_full",
                "s3_pit_stop",
                "s4_close_racing",
                "s5_multi_circuit",
                "s6_udp_smoke",
            ],
        )
        austria = loaded[0]
        self.assertIn("only laps 14-21", austria.description)
        self.assertEqual(austria.session_uid, 2700679692537707)
        self.assertFalse(austria.synthetic)
        self.assertEqual(austria.fidelity, Fidelity.PROCESSED)
        barcelona = loaded[1]
        self.assertIn("Synthetic", barcelona.description)
        self.assertEqual(barcelona.expected["decided_laps"], list(range(1, 67)))
        smoke = loaded[5]
        self.assertTrue(smoke.synthetic)
        self.assertEqual(smoke.fidelity, Fidelity.RECONSTRUCTED_UDP)
        self.assertEqual(loaded[4].expected["skip_reason"], "requires DB export or future raw recordings")

    def test_expectations_allowlist_loads(self) -> None:
        paths = load_expectations(EXPECTATIONS / "s1_austria_red_flag.json")
        self.assertEqual(paths, [])


class SyntheticLoaderTests(unittest.TestCase):
    def test_v1_and_v2_barcelona_are_labelled_synthetic(self) -> None:
        for version in ("v1", "v2"):
            source = load_processed(
                f"models/phase6/synthetic_race_barcelona/{version}/scenario_A_normal.jsonl"
            )
            self.assertTrue(source.synthetic)
            self.assertEqual(source.label, "synthetic")
            self.assertEqual(source.version, version)
            self.assertEqual(source.laps_in_file, 66)
            self.assertEqual(source.track, "Catalunya")
            self.assertEqual(source.snapshots[27].lap_number, 28)
            self.assertTrue(source.snapshots[27].is_inlap)
            self.assertEqual(source.snapshots[28].compound_at_start, 18)

    def test_scenario_d_keeps_the_close_gap(self) -> None:
        source = load_processed(
            "models/phase6/synthetic_race_barcelona/v2/scenario_D_unpredictable.jsonl"
        )
        self.assertTrue(source.synthetic)
        gap = source.gaps[6].avg_delta_to_front_ms
        self.assertIsNotNone(gap)
        self.assertLess(gap, 1000.0)

    def test_the_austria_fixture_is_a_derived_slice(self) -> None:
        source = load_processed("tests/fixtures/austria_red_flag_recovery.json")
        self.assertFalse(source.synthetic)
        self.assertEqual(source.label, "derived fixture")
        self.assertEqual(source.session_uid, 2700679692537707)
        self.assertIn("steps", source.recovery or {})


class CompareTests(unittest.TestCase):
    def test_an_injected_box_move_is_a_regression_and_an_allowlist_is_an_improvement(self) -> None:
        baseline = _report(
            laps_processed=(
                LapProcessed(16, "BOX", "box"),
                LapProcessed(17, "STAY_OUT", None),
            ),
            radio_events=(RadioEvent("evt_1", "box", 40, "queued"),),
        )
        changed = _report(
            laps_processed=(
                LapProcessed(16, "STAY_OUT", None),
                LapProcessed(17, "BOX", "box"),
            ),
            radio_events=(
                RadioEvent("evt_1", "box", 40, "queued"),
                RadioEvent("evt_2", "box", 40, "played"),
            ),
        )
        result = compare(baseline, changed, expectations=["radio_frequency.box"])
        self.assertIn("laps.16.action", result["regression"])
        self.assertIn("laps.17.action", result["regression"])
        self.assertIn("radio_frequency.box", result["expected_improvement"])
        self.assertEqual(result["scenario_id"], "cmp")
        self.assertNotIn("radio_frequency.box", result["regression"])

    def test_equal_reports_have_no_changes(self) -> None:
        report = _report(laps_processed=(LapProcessed(1, "STAY_OUT", None),))
        result = compare(report, report, expectations=[])
        self.assertEqual(result["changes"], [])
        self.assertEqual(result["regression"], [])


if __name__ == "__main__":
    unittest.main()
