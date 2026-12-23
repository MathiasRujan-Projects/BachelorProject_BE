"""REAL_PROCESSED replay: small real database slices through the processed harness.

The fixtures in tests/replay/real/ are trimmed lap-level rows from the owner's
read-only export (replay_exports_v2/race_sessions.zip). They are processed
fidelity: no socket, no parser, no listener, no database writer. They are not
raw UDP and not evidence of live gameplay. The full export is not in git.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("F1_RADIO_PLANNER", "rules")

from telemetry.replay.contract import ReplayReport  # noqa: E402
from telemetry.replay.report import comparable  # noqa: E402
from tests.replay.real_processed import (  # noqa: E402
    LABEL,
    _status_at,
    load_fixture,
    load_real_scenario,
    run_fixture,
    summarize,
    to_source,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "replay" / "real"
SCENARIOS = ROOT / "tests" / "replay" / "real_scenarios"
BASELINES = ROOT / "tests" / "replay" / "baselines"
MAX_FIXTURE_BYTES = 100_000


def _matches_baseline(test: unittest.TestCase, report: ReplayReport) -> None:
    path = BASELINES / f"{report.scenario_id}.json"
    test.assertTrue(path.is_file(), f"missing baseline {path.name}")
    stored = ReplayReport.from_json(path.read_text(encoding="utf-8"))
    test.assertEqual(comparable(report), comparable(stored))


class RealFixtureFilesTests(unittest.TestCase):
    def test_fixtures_are_small_labelled_and_have_provenance(self) -> None:
        paths = sorted(FIXTURES.glob("*.json"))
        self.assertEqual(len(paths), 11)
        total = 0
        for path in paths:
            size = path.stat().st_size
            total += size
            self.assertLess(size, MAX_FIXTURE_BYTES, path.name)
            fixture = load_fixture(path)
            self.assertEqual(fixture["label"], LABEL)
            self.assertEqual(fixture["fidelity"], "processed")
            self.assertIs(fixture["synthetic"], False)
            prov = fixture["provenance"]
            for key in ("session_uid", "track", "track_id", "lap_range", "source"):
                self.assertIn(key, prov, path.name)
            self.assertIn(str(prov["session_uid"]), path.name)
            text = path.read_text(encoding="utf-8").lower()
            self.assertNotIn("password", text)
            self.assertNotIn("postgresql://", text)
        self.assertLess(total, 400_000)

    def test_seven_distinct_circuits(self) -> None:
        tracks = {load_fixture(p)["provenance"]["track_id"] for p in FIXTURES.glob("*.json")}
        self.assertEqual(len(tracks), 7)

    def test_missing_laps_stay_missing(self) -> None:
        austria = load_fixture(FIXTURES / "austria_2700679692537707_l1-36.json")
        laps = [lap["lap_number"] for lap in austria["laps"]]
        self.assertNotIn(18, laps)
        self.assertIsNone(next(l for l in austria["laps"] if l["lap_number"] == 17)["lap_time_ms"])
        source = to_source(austria)
        self.assertIs(source.synthetic, False)
        self.assertEqual(source.label, LABEL)
        self.assertEqual(len(source.snapshots), 35)
        self.assertTrue(next(s for s in source.snapshots if s.lap_number == 1).standing_start)

    def test_red_flag_events_are_real_rows(self) -> None:
        austria = load_fixture(FIXTURES / "austria_2700679692537707_l1-36.json")
        codes = [(e["event_type"], round(e["session_time"], 1)) for e in austria["events"]]
        self.assertIn(("RDFL", 1198.2), codes)
        self.assertIn(("LGOT", 1920.3), codes)

    def test_status_at_keeps_pre_window_safety_car(self) -> None:
        """Regression: session-start SC sample at t=0 must not clear status_before_window."""
        fixture = {
            "status_before_window": 2,
            "laps": [{"session_time_start": 100.0, "session_time_end": 110.0}],
            "safety_car_status": [[0.0, 0], [105.0, 1]],
        }
        self.assertEqual(_status_at(fixture, 103.0), 2)
        self.assertEqual(_status_at(fixture, 108.0), 1)


class RadioRepetitionFixtureTests(unittest.TestCase):
    def _run_fixture(self, path: str):
        fixture = load_fixture(FIXTURES / path)
        scenario = {
            "id": f"radio_rep_{path}",
            "source_path": str(FIXTURES / path),
            "fidelity": "processed",
            "synthetic": False,
            "mode": "processed",
            "pace": "flat",
            "speed": 1000.0,
            "tags": ["real_processed"],
            "track": fixture["provenance"]["track"],
            "session_uid": int(fixture["provenance"]["session_uid"]),
            "replay_format_version": 1,
            "description": "radio repetition fixture",
            "assertions": [{"name": "no_unexpected_exceptions", "params": {}}],
            "expected": {"data_origin": LABEL},
        }
        from telemetry.replay.processed import unsigned_session_uid

        scenario["session_uid"] = unsigned_session_uid(int(fixture["provenance"]["session_uid"]))
        with tempfile.TemporaryDirectory() as tmp:
            return run_fixture(fixture, scenario, Path(tmp) / scenario["id"])

    def test_suzuka_early_fuel_not_every_lap(self) -> None:
        report = self._run_fixture("suzuka_2370231410238204587_l1-12.json")
        fuel = [
            int(r["lap"])
            for r in report.session_transitions
            if r.get("kind") == "radio_timing" and r.get("code") == "fuel_critical"
        ]
        self.assertLessEqual(len(fuel), 4, fuel)

    def test_monaco_pit_window_fixture_clean(self) -> None:
        report = self._run_fixture("monaco_-4673527392356552328_l53-66.json")
        failed = [a.name for a in report.assertions if not a.passed]
        self.assertEqual(failed, [])


class RealScenarioTests(unittest.TestCase):
    def _run(self, name: str):
        scenario, fixture = load_real_scenario(SCENARIOS / f"{name}.json")
        with tempfile.TemporaryDirectory() as tmp:
            report = run_fixture(fixture, scenario, Path(tmp) / scenario["id"])
        return scenario, report

    def _assert_clean(self, report, *, baseline: bool = True) -> None:
        failed = [(a.name, a.detail) for a in report.assertions if not a.passed]
        self.assertEqual(failed, [])
        if baseline:
            _matches_baseline(self, report)
        self.assertEqual(list(report.exceptions), [])
        self.assertEqual(report.fidelity.value, "processed")
        self.assertIs(report.synthetic, False)
        self.assertIn("socket", report.components_bypassed)
        self.assertIn("parser", report.components_bypassed)
        for row in report.session_transitions:
            self.assertIsNot(row.get("operational_promoted"), True)
            self.assertIsNot(row.get("phase8_action_source"), True)
            if row.get("kind") == "lap_decision" and row.get("action") in ("BOX", "STAY_OUT"):
                self.assertEqual(row.get("source"), "phase5")

    def test_austria_red_flag_real(self) -> None:
        _scenario, report = self._run("r1_austria_red_flag_real")
        self._assert_clean(report)
        facts = summarize(report)
        self.assertEqual(facts["skipped_laps"], [17, 18])
        codes = [code for code, _lap in facts["track_codes"]]
        self.assertEqual(codes[0], "track:red_flag")
        self.assertIn("track:restart", codes)
        self.assertNotIn(17, facts["decided_laps"])
        self.assertNotIn(18, facts["decided_laps"])
        self.assertIn(19, facts["decided_laps"])

    def test_spa_red_flag_real(self) -> None:
        _scenario, report = self._run("r2_spa_red_flag_real")
        self._assert_clean(report)
        self.assertEqual(summarize(report)["skipped_laps"], [12, 13])

    def test_safety_car_real(self) -> None:
        for name in ("r3_madrid_safety_car_real", "r4_monza_safety_car_pit_real"):
            with self.subTest(name=name):
                _scenario, report = self._run(name)
                self._assert_clean(report)
                codes = [code for code, _lap in summarize(report)["track_codes"]]
                self.assertIn("track:sc_deployed", codes)
                self.assertIn("track:restart", codes)

    def test_multi_circuit_real(self) -> None:
        seen = set()
        for path in sorted(SCENARIOS.glob("*.json")):
            scenario = json.loads(path.read_text(encoding="utf-8"))
            if "multi_circuit" not in scenario["tags"]:
                continue
            with self.subTest(scenario=scenario["id"]):
                _scenario, report = self._run(scenario["id"])
                self._assert_clean(report)
                self.assertGreater(len(report.laps_processed), 0)
                seen.add(scenario["track"])
        self.assertEqual(len(seen), 7)


if __name__ == "__main__":
    unittest.main()
