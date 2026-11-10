"""Frozen ns1 validation: leakage, identity, no promotion, no silent fallback."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.next_stint import NS_CANDIDATE, NS_VERSION  # noqa: E402
from telemetry.ns1_validation import (  # noqa: E402
    BASELINE_IDENTITY,
    CANDIDATE_IDENTITY,
    SEVERE_REGRESSION_S,
    algorithm_freeze,
    assert_calibration_identity,
    assert_candidate_unchanged,
    assert_no_session_leak,
    calibration_is_ready,
    evaluate_locked,
    refuse_production_v1_for_ns1,
    score_acceptance,
    split_sessions,
)
from telemetry.pit_window import Calibration, load_active  # noqa: E402
from telemetry.strategy_benchmark import production_fingerprint  # noqa: E402
from tests.test_strategy_benchmark import _cal, _curve, _identical_models, _lap, _replay_race  # noqa: E402


def _ready_cal(identity: str, threshold: float | None = 800.0, version: str = "locked") -> Calibration:
    cal = _cal(threshold)
    cal.engineer_model = identity
    cal.version = version
    return cal


class FreezeTests(unittest.TestCase):
    def test_algorithm_matches_on_disk_ns1(self) -> None:
        live = algorithm_freeze(BACKEND)
        self.assertEqual(live["version"], NS_VERSION)
        self.assertEqual(live["candidate"], NS_CANDIDATE)
        self.assertEqual(live["engineer_model"], CANDIDATE_IDENTITY)
        self.assertNotIn("fp1", live["engineer_model"])
        model = json.loads((BACKEND / "models/phase6/next_stint/ns1/model.json").read_text(encoding="utf-8"))
        self.assertEqual(live["coef"], model["coef"])
        self.assertEqual(live["n0_laps"], model["n0_laps"])

    def test_hash_mismatch_is_detected(self) -> None:
        live = algorithm_freeze(BACKEND)
        tampered = json.loads(json.dumps({"algorithm": live}))
        tampered["algorithm"]["model_json_sha256"] = "0" * 64
        with self.assertRaises(AssertionError):
            assert_candidate_unchanged(tampered, BACKEND)

    def test_coef_change_is_detected(self) -> None:
        live = algorithm_freeze(BACKEND)
        payload = {"algorithm": dict(live)}
        payload["algorithm"]["coef"] = [0.0, 0.0]
        with self.assertRaises(AssertionError):
            assert_candidate_unchanged(payload, BACKEND)


class SplitTests(unittest.TestCase):
    def test_new_uid_after_cutoff_is_validation(self) -> None:
        sessions = [
            {"session_uid": "old", "first_seen_at": "2026-01-01T00:00:00", "track": "A"},
            {"session_uid": "new", "first_seen_at": "2026-11-20T00:00:00", "track": "B"},
        ]
        split = split_sessions(sessions, ["old"], cutoff_iso="2026-11-10T00:00:00")
        self.assertEqual([s["session_uid"] for s in split["validation"]], ["new"])
        self.assertEqual(split["n_development"], 1)

    def test_evaluation_uid_cannot_be_in_training(self) -> None:
        assert_no_session_leak(["a", "b"], ["c"])
        with self.assertRaises(AssertionError):
            assert_no_session_leak(["a", "b"], ["b"])


class IdentityTests(unittest.TestCase):
    def test_ns1_calibration_rejects_phase5_v2_identity(self) -> None:
        wrong = _ready_cal(BASELINE_IDENTITY)
        with self.assertRaises(AssertionError):
            assert_calibration_identity(wrong, CANDIDATE_IDENTITY)

    def test_refuses_production_v1_object_for_ns1(self) -> None:
        active = load_active()
        self.assertIsNotNone(active)
        self.assertEqual(active.engineer_model, BASELINE_IDENTITY)
        ns1 = _ready_cal(CANDIDATE_IDENTITY, version=active.version)
        with self.assertRaises(AssertionError):
            refuse_production_v1_for_ns1(ns1, active)

    def test_missing_threshold_is_not_ready(self) -> None:
        self.assertFalse(calibration_is_ready(_ready_cal(CANDIDATE_IDENTITY, None)))
        self.assertTrue(calibration_is_ready(_ready_cal(CANDIDATE_IDENTITY, 800.0)))


class MatchedEvalTests(unittest.TestCase):
    def test_baseline_and_ns1_share_laps_and_do_not_fall_back(self) -> None:
        eng = _curve(12, 18, 100_000.0, 110_000.0, 130_000.0)
        judge = _curve(12, 18, 100_000.0, 90_000.0, 130_000.0)
        models = _identical_models(eng)
        laps = [_lap(n, 8.0, eng, judge, **models) for n in range(10, 16)]
        races = [_replay_race("val1", 99, "NewTrack", laps)]
        cal_a = _ready_cal(BASELINE_IDENTITY, 50.0, "locked_dev_phase5_v2")
        cal_c = _ready_cal(CANDIDATE_IDENTITY, 50.0, "locked_dev_ns1")
        out = evaluate_locked(races, cal_a, cal_c)
        self.assertTrue(out["available"])
        self.assertEqual(out["policies"]["A"]["n_stints"], out["policies"]["C"]["n_stints"])
        self.assertEqual(out["policies"]["A"]["n_decision_laps"], out["policies"]["C"]["n_decision_laps"])
        self.assertEqual(out["policies"]["C"]["engineer_model"], CANDIDATE_IDENTITY)
        self.assertEqual(out["policies"]["A"]["engineer_model"], BASELINE_IDENTITY)
        self.assertNotEqual(out["policies"]["C"]["calibration_version"], "v1")

    def test_unavailable_when_ns1_threshold_missing(self) -> None:
        eng = _curve(12, 18, 100_000.0, 110_000.0, 130_000.0)
        judge = _curve(12, 18, 100_000.0, 90_000.0, 130_000.0)
        models = _identical_models(eng)
        races = [_replay_race("val1", 99, "X", [_lap(10, 8.0, eng, judge, **models)])]
        cal_a = _ready_cal(BASELINE_IDENTITY, 800.0)
        cal_c = _ready_cal(CANDIDATE_IDENTITY, None)
        out = evaluate_locked(races, cal_a, cal_c)
        self.assertFalse(out["available"])
        self.assertIn("unavailable", out["reason"])
        self.assertNotIn("policies", out)

    def test_empty_validation_races_are_unavailable(self) -> None:
        out = evaluate_locked([], _ready_cal(BASELINE_IDENTITY), _ready_cal(CANDIDATE_IDENTITY))
        self.assertFalse(out["available"])
        acc = score_acceptance(out)
        self.assertFalse(acc["available"])
        self.assertFalse(acc["ready_to_promote"])


class PromotionGuardTests(unittest.TestCase):
    def test_prepare_skip_db_does_not_write_active_or_change_production(self) -> None:
        from telemetry.ns1_validation import prepare, validation_dir

        before = production_fingerprint(BACKEND)
        ns_active = BACKEND / "models/phase6/next_stint/active.json"
        self.assertFalse(ns_active.exists())
        # Write into a temp tree by patching find_backend_dir via isolated output: call prepare on BACKEND
        # but copy would be huge. Instead run prepare(skip_db=True) and restore nothing — it writes
        # models/phase6/ns1_validation_2026-11-10 which is the intended experiment folder.
        result = prepare(BACKEND, skip_db=True)
        after = production_fingerprint(BACKEND)
        self.assertEqual(before, after)
        self.assertFalse(ns_active.exists())
        active = json.loads((BACKEND / "models/phase6/pit_window/active.json").read_text(encoding="utf-8"))
        self.assertEqual(active["active"], "v1")
        d = Path(result["directory"])
        self.assertTrue((d / "candidate_manifest.json").exists())
        self.assertTrue((d / "dev_calibration" / "ns1.json").exists())
        ns_cal = json.loads((d / "dev_calibration" / "ns1.json").read_text(encoding="utf-8"))
        self.assertEqual(ns_cal["engineer_model"], "ns1")
        v1 = json.loads((BACKEND / "models/phase6/pit_window/v1/calibration.json").read_text(encoding="utf-8"))
        self.assertEqual(v1["engineer_model"], "phase5_v2")
        self.assertNotEqual(ns_cal.get("box_threshold_ms"), None)
        self.assertFalse(result["status"]["independent_results_exist"])
        self.assertEqual(result["status"]["n_validation_races"], 0)

    def test_severe_regression_threshold_is_not_the_5_race_mean(self) -> None:
        self.assertGreater(SEVERE_REGRESSION_S, 5.0)
        self.assertNotEqual(SEVERE_REGRESSION_S, 1.82)


if __name__ == "__main__":
    unittest.main()
