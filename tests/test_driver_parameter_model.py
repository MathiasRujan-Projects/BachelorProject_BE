"""Phase 7.3 driver-parameter model: causality, adaptation, no production writes."""
from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.driver_parameter_model import (  # noqa: E402
    MIN_PROFILE_RACES,
    PHASE5_ASSESSMENT,
    SCHEMA_VERSION,
    DriverParameterProfile,
    LiveAdapter,
    artifact_dir,
    estimate_profile,
    evaluate_ablation,
    impersonal_prior,
    leave_one_race_stability,
    prior_from_profile,
    profile_from_earlier,
)
from telemetry.personalized_ml import ExperimentCorpus, chronological_races  # noqa: E402
from telemetry.strategy_model import FUEL_EFFECT_MS_PER_KG, _phase5_prediction, fit_prior  # noqa: E402
from tests.test_personalized_ml import _bundle, _corpus  # noqa: E402

SRC = (BACKEND / "telemetry" / "driver_parameter_model.py").read_text(encoding="utf-8")
EVAL = (BACKEND / "telemetry" / "driver_parameter_eval.py").read_text(encoding="utf-8")


class SelectionTests(unittest.TestCase):
    def test_requires_five_earlier_races(self) -> None:
        races = chronological_races(_corpus(4).races)
        self.assertIsNone(profile_from_earlier(races[:4], races[3] if len(races) > 3 else races[-1]))
        self.assertLess(len(races), MIN_PROFILE_RACES + 1)

    def test_profile_excludes_target_and_future(self) -> None:
        races = chronological_races(_corpus(7).races)
        profile = profile_from_earlier(races[:5], races[5])
        self.assertIsNotNone(profile)
        self.assertNotIn(races[5].session_uid, profile.session_uids_pg)
        self.assertTrue(set(profile.session_uids_pg).isdisjoint({r.session_uid for r in races[5:]}))
        self.assertGreaterEqual(profile.n_races, MIN_PROFILE_RACES)


class EstimationTests(unittest.TestCase):
    def test_slope_and_fuel_units(self) -> None:
        races = chronological_races(_corpus(6).races)[:6]
        profile = estimate_profile(races)
        self.assertEqual(profile.slope_global_ms.unit, "ms/lap")
        self.assertEqual(profile.fuel_kg.unit, "kg/lap")
        self.assertEqual(profile.wear_global_pct.unit, "%/lap")
        self.assertTrue(profile.slope_global_ms.identifiable)
        self.assertGreater(profile.fuel_kg.n, 0)
        self.assertEqual(profile.schema_version, SCHEMA_VERSION)

    def test_intensity_not_forced_into_wear(self) -> None:
        profile = estimate_profile(chronological_races(_corpus(6).races)[:6])
        self.assertFalse(profile.intensity_wear_corr.identifiable)

    def test_leave_one_race_excludes_dropped_and_needs_six(self) -> None:
        five = chronological_races(_corpus(5).races)[:5]
        self.assertEqual(leave_one_race_stability(five).get("n_refits"), 0)
        races = chronological_races(_corpus(7).races)[:7]
        out = leave_one_race_stability(races)
        self.assertEqual(out["n_refits"], 7)
        dropped_uids = {d["dropped_session_uid"] for d in out["drops"]}
        self.assertEqual(len(dropped_uids), 7)
        self.assertIn("slope_global_ms", out["summary"])

    def test_public_json_roundtrip(self) -> None:
        profile = estimate_profile(chronological_races(_corpus(6).races)[:6])
        blob = json.dumps(profile.public())
        raw = json.loads(blob)
        self.assertEqual(raw["n_races"], 6)
        self.assertIn("slope_global_ms", raw)


class PriorTests(unittest.TestCase):
    def test_impersonal_prior_is_empty_corpus_fallback(self) -> None:
        p = impersonal_prior()
        self.assertEqual(p.slope_fallback_ms, 0.0)
        self.assertEqual(p.wear_fallback_pct, 0.0)
        self.assertIsNone(p.fuel_rate_kg)
        self.assertEqual(p.train_session_uids, [])
        self.assertIsNone(p.slope_model)

    def test_profile_prior_does_not_include_target_uid(self) -> None:
        races = chronological_races(_corpus(7).races)
        profile = profile_from_earlier(races[:6], races[6])
        prior = prior_from_profile(profile)
        self.assertNotIn(races[6].session_uid, prior.train_session_uids)


class AdaptationTests(unittest.TestCase):
    def test_stint_change_commits_and_keeps_persistent_mean(self) -> None:
        races = chronological_races(_corpus(6).races)
        profile = estimate_profile(races[:6])
        before = profile.slope_global_ms.value
        adapter = LiveAdapter(profile)
        race = _bundle(99, "Spa", 20, n=36, slope_ms=120.0, extra_ms=0.0)
        hist = race.snapshots_player
        # Walk far enough that a synthetic single-stint never commits until the end.
        for s in hist[:10]:
            seen = [x for x in hist if x.lap_number <= s.lap_number]
            adapter.observe(s, seen)
        self.assertEqual(adapter.last_stint_id, 1)
        self.assertIsNone(adapter.last_committed_stint)
        self.assertAlmostEqual(adapter.profile.slope_global_ms.value or 0.0, before or 0.0, places=6)

    def test_missing_inputs_do_not_crash(self) -> None:
        races = chronological_races(_corpus(6).races)
        adapter = LiveAdapter(estimate_profile(races[:6]))
        adapter._commit_stint([])
        adapter.observe(races[0].snapshots_player[3], races[0].snapshots_player[:4])


class LeakageEvalTests(unittest.TestCase):
    def test_evaluate_does_not_call_stored_dna_json(self) -> None:
        with patch("telemetry.driver_dna.load_profile") as mocked:
            evaluate_ablation(_corpus(7))
            mocked.assert_not_called()

    def test_matched_abcd_counts(self) -> None:
        results = evaluate_ablation(_corpus(7))
        matched = results["pace"]["1"]["abcd_matched"]
        self.assertEqual(matched["A"]["n"], matched["C"]["n"])
        self.assertEqual(matched["A"]["n"], matched["D"]["n"])
        self.assertGreater(matched["A"]["n"], 0)
        self.assertGreaterEqual(results["n_cd_folds"], 1)

    def test_phase5_a_matches_strategy_model(self) -> None:
        races = chronological_races(_corpus(3).races)
        prior = fit_prior(races[0].snapshots_all)
        current = races[1].snapshots_player[12]
        seen = [s for s in races[1].snapshots_player if s.lap_number <= current.lap_number]
        p5 = _phase5_prediction(current, seen, prior, 1)
        from telemetry.driver_parameter_model import _predict

        ours = _predict(current, seen, prior, 1, None)
        self.assertAlmostEqual(ours["cum_time_ms"], p5["cum_time_ms"], places=6)

    def test_early_folds_mark_cd_unavailable(self) -> None:
        results = evaluate_ablation(_corpus(4))
        self.assertEqual(results["n_cd_folds"], 0)


class ProductionGuardTests(unittest.TestCase):
    def test_source_has_no_dml(self) -> None:
        blob = (SRC + "\n" + EVAL).upper()
        for needle in ("INSERT INTO", "UPDATE LAP", "DELETE FROM", "DROP TABLE"):
            self.assertNotIn(needle, blob)

    def test_artifact_dir_is_not_phase72(self) -> None:
        path = artifact_dir(BACKEND)
        self.assertEqual(path.name, "driver_parameter_model_v1")
        self.assertNotEqual(path.name, "personalized_ml_v1")

    def test_no_active_json(self) -> None:
        self.assertFalse((artifact_dir(BACKEND) / "active.json").exists())

    def test_assessment_distinguishes_online_and_historical(self) -> None:
        self.assertIn("historical_slope_prior", PHASE5_ASSESSMENT["already_driver_specific"])
        self.assertIn("online_slope_blend", PHASE5_ASSESSMENT["already_driver_specific"])
        self.assertIn("one_driver", PHASE5_ASSESSMENT)


if __name__ == "__main__":
    unittest.main()
