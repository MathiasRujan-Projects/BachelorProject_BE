"""Result, synthetic label and coverage on scenario reports and the CLI."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("F1_RADIO_PLANNER", "rules")

from telemetry.replay import __main__ as cli  # noqa: E402
from telemetry.replay.contract import Fidelity, ReplayContractError, ReplayReport, Scenario  # noqa: E402
from telemetry.replay.harness import classify_coverage, run_scenario  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]
SCENARIOS = BACKEND / "tests" / "replay" / "scenarios"
REAL_SCENARIOS = BACKEND / "tests" / "replay" / "real_scenarios"
BASELINES = BACKEND / "tests" / "replay" / "baselines"


def _load(name: str) -> Scenario:
    return Scenario.load(SCENARIOS / f"{name}.json")


class SkipIsNotPassTests(unittest.TestCase):
    def test_s5_report_is_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = run_scenario(_load("s5_multi_circuit"), Path(tmp) / "s5")
            stored = json.loads((Path(tmp) / "s5" / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report.result, "skip")
        self.assertEqual(stored["result"], "skip")
        self.assertNotEqual(stored["result"], "pass")
        self.assertEqual(stored["coverage"], "none")
        self.assertEqual(ReplayReport.from_dict(stored).result, "skip")

    def test_cli_prints_skip_counts_and_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "scenarios"
            folder.mkdir()
            shutil.copy(SCENARIOS / "s5_multi_circuit.json", folder)
            shutil.copy(SCENARIOS / "s6_udp_smoke.json", folder)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(["test-all", "--dir", str(folder), "--out", str(Path(tmp) / "out")])
        text = out.getvalue()
        self.assertEqual(code, 0)
        s5 = next(line for line in text.splitlines() if line.startswith("scenario=s5_multi_circuit"))
        self.assertIn("result=skip", s5)
        self.assertNotIn("result=pass", s5)
        self.assertIn("coverage=none", s5)
        self.assertIn("scenarios: 2 pass=1 fail=0 skip=1 failed=false", text)

    def test_a_failed_assertion_is_fail_not_skip(self) -> None:
        payload = json.loads((SCENARIOS / "s6_udp_smoke.json").read_text(encoding="utf-8"))
        payload["expected"]["packets_sent"] = 6
        payload["assertions"].append({"name": "expected_laps", "params": {"decided_laps": [99]}})
        scenario = Scenario.from_dict(payload)
        with tempfile.TemporaryDirectory() as tmp:
            report = run_scenario(scenario, Path(tmp) / "s6")
        self.assertEqual(report.result, "fail")


class SyntheticLabelTests(unittest.TestCase):
    def test_barcelona_is_synthetic(self) -> None:
        scenario = _load("s2_barcelona_normal_full")
        self.assertEqual(scenario.expected["data_origin"], "synthetic")
        self.assertIs(scenario.fidelity, Fidelity.PROCESSED)
        self.assertTrue(scenario.synthetic)
        stored = json.loads((BASELINES / "s2_barcelona_normal_full.json").read_text(encoding="utf-8"))
        self.assertIs(stored["synthetic"], True)
        self.assertTrue(ReplayReport.from_dict(stored).synthetic)

    def test_synthetic_follows_data_origin_on_every_scenario(self) -> None:
        for path in sorted(SCENARIOS.glob("*.json")):
            payload = json.loads(path.read_text(encoding="utf-8"))
            with self.subTest(scenario=path.name):
                origin = payload["expected"].get("data_origin")
                self.assertEqual(payload["synthetic"], origin == "synthetic", path.name)
                self.assertEqual(Scenario.from_dict(payload).synthetic, origin == "synthetic")
        for path in sorted(REAL_SCENARIOS.glob("*.json")):
            with self.subTest(scenario=path.name):
                self.assertFalse(Scenario.load(path).synthetic)

    def test_processed_synthetic_report_is_labelled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = run_scenario(_load("s3_pit_stop"), Path(tmp) / "s3")
            stored = json.loads((Path(tmp) / "s3" / "report.json").read_text(encoding="utf-8"))
        self.assertTrue(report.synthetic)
        self.assertIs(stored["synthetic"], True)
        self.assertEqual(stored["coverage"], "synthetic")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._print_report(report)
        self.assertIn("synthetic=true coverage=synthetic result=pass", out.getvalue())

    def test_reconstructed_must_still_be_synthetic(self) -> None:
        payload = json.loads((SCENARIOS / "s6_udp_smoke.json").read_text(encoding="utf-8"))
        payload["synthetic"] = False
        with self.assertRaises(ReplayContractError):
            Scenario.from_dict(payload)

    def test_old_report_without_new_keys_loads(self) -> None:
        stored = json.loads((BASELINES / "s6_udp_smoke.json").read_text(encoding="utf-8"))
        for key in ("result", "coverage", "coverage_gaps"):
            stored.pop(key)
        report = ReplayReport.from_dict(stored)
        self.assertIsNone(report.result)
        self.assertIsNone(report.coverage)


class CoverageTests(unittest.TestCase):
    EXPECTED = {
        "s1_austria_red_flag": "partial",
        "s2_barcelona_normal_full": "synthetic",
        "s3_pit_stop": "synthetic",
        "s4_close_racing": "synthetic",
        "s5_multi_circuit": "none",
        "s6_udp_smoke": "synthetic",
    }

    def test_s1_to_s6(self) -> None:
        for name, wanted in self.EXPECTED.items():
            with self.subTest(scenario=name):
                coverage, gaps = classify_coverage(_load(name))
                self.assertEqual(coverage, wanted)
                self.assertTrue(gaps)
        _coverage, s1_gaps = classify_coverage(_load("s1_austria_red_flag"))
        self.assertTrue(any("derived fixture" in gap for gap in s1_gaps))

    def test_real_scenarios_are_real_with_gaps(self) -> None:
        paths = sorted(REAL_SCENARIOS.glob("*.json"))
        self.assertEqual(len(paths), 7)
        for path in paths:
            with self.subTest(scenario=path.name):
                coverage, gaps = classify_coverage(Scenario.load(path))
                self.assertEqual(coverage, "real")
                self.assertIn("processed: no socket, parser, listener or database writer", gaps)

    def test_raw_udp_is_real_and_coverage_cannot_be_raised(self) -> None:
        payload = json.loads((SCENARIOS / "s5_multi_circuit.json").read_text(encoding="utf-8"))
        payload["expected"] = {"data_origin": "raw_udp"}
        payload["fidelity"] = payload["mode"] = "raw_udp"
        self.assertEqual(classify_coverage(Scenario.from_dict(payload))[0], "real")
        synthetic = json.loads((SCENARIOS / "s3_pit_stop.json").read_text(encoding="utf-8"))
        synthetic["expected"]["coverage"] = "real"
        with self.assertRaises(ReplayContractError):
            classify_coverage(Scenario.from_dict(synthetic))


if __name__ == "__main__":
    unittest.main()
