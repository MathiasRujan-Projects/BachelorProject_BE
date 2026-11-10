"""Offline residual lap-time experiment: targets, reconstruction, isolation, artifacts."""
from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.decision_engine import ENGINE_VERSION, MODE_SOURCE_NAIVE, EngineConfig, decide  # noqa: E402
from telemetry.ml_models import (  # noqa: E402
    FEATURE_COLUMNS,
    FORBIDDEN_FEATURE_TOKENS,
    build_samples,
    extract_features,
    models_dir,
    naive_previous,
)
from telemetry.residual_models import (  # noqa: E402
    CANDIDATE_MODEL,
    PROMOTION_CRITERIA,
    baseline_delta_ms,
    current_lap_ms,
    evaluate_residual_split,
    filter_residual,
    reconstruct_next_ms,
    residual_valid,
    run_residual_loro,
    true_delta_ms,
    write_residual_eval_dir,
)
from tests.test_ml_models import _s, _stint  # noqa: E402


class PromotionLockTests(unittest.TestCase):
    def test_criteria_are_locked_before_any_corpus_run(self) -> None:
        self.assertEqual(CANDIDATE_MODEL, "ridge")
        self.assertEqual(PROMOTION_CRITERIA["candidate_model"], "ridge")
        self.assertEqual(PROMOTION_CRITERIA["min_fold_wins_vs_zero_residual"], 12)
        self.assertEqual(PROMOTION_CRITERIA["n_folds_expected"], 20)
        self.assertTrue(PROMOTION_CRITERIA["reconstructed_mae_strictly_better_than_zero_residual"])
        self.assertTrue(PROMOTION_CRITERIA["passing_does_not_deploy_live"])
        self.assertTrue(PROMOTION_CRITERIA["corpus_is_exploratory"])


class TargetTests(unittest.TestCase):
    def test_delta_is_next_minus_current(self) -> None:
        hist = _stint(1, "Alpha", 10, 80_000)
        samples = {s.lap_number: s for s in build_samples(hist)}
        row = samples[4]
        self.assertTrue(residual_valid(row))
        expected = float(hist[4].lap_time_ms) - float(hist[3].lap_time_ms)
        self.assertAlmostEqual(true_delta_ms(row), expected)
        self.assertAlmostEqual(current_lap_ms(row), float(hist[3].lap_time_ms))

    def test_reconstruct_recovers_absolute_next_lap(self) -> None:
        hist = _stint(1, "Alpha", 8, 80_000)
        samples = {s.lap_number: s for s in build_samples(hist)}
        row = samples[3]
        recon = reconstruct_next_ms(current_lap_ms(row), true_delta_ms(row))
        self.assertAlmostEqual(recon, float(row.y_next_lap_time_ms))
        self.assertAlmostEqual(recon, float(hist[3].lap_time_ms))

    def test_last_lap_is_not_residual_valid(self) -> None:
        hist = _stint(1, "Alpha", 8, 80_000)
        last = [s for s in build_samples(hist) if s.lap_number == 8][0]
        self.assertFalse(residual_valid(last))

    def test_zero_residual_matches_naive_previous(self) -> None:
        hist = _stint(1, "Alpha", 10, 80_000)
        for sample in filter_residual(build_samples(hist)):
            zero_next = reconstruct_next_ms(current_lap_ms(sample), baseline_delta_ms(sample, "zero_residual"))
            self.assertAlmostEqual(zero_next, float(naive_previous(sample, "next_lap_time_ms")))
            self.assertAlmostEqual(zero_next, current_lap_ms(sample))


class CausalTests(unittest.TestCase):
    def test_features_are_phase4_causal_columns(self) -> None:
        joined = " ".join(c.lower() for c in FEATURE_COLUMNS)
        for tok in FORBIDDEN_FEATURE_TOKENS:
            self.assertNotIn(tok, joined)

    def test_mutating_next_lap_does_not_change_features_or_current(self) -> None:
        hist = _stint(1, "Alpha", 10, 80_000)
        current = hist[4]
        a = extract_features(current, hist)
        hist_mut = list(hist)
        nxt = hist[5]
        hist_mut[5] = _s(
            nxt.lap_number,
            session_uid=nxt.session_uid,
            track=nxt.track,
            lap_time_ms=999_999,
            wear_delta_avg=50.0,
            pit_this_lap=True,
            is_inlap=True,
        )
        b = extract_features(current, hist_mut)
        self.assertEqual(a, b)
        samples = {s.lap_number: s for s in build_samples(hist)}
        self.assertAlmostEqual(current_lap_ms(samples[5]), float(a["lap_time_ms"]))


class IsolationTests(unittest.TestCase):
    def test_loro_does_not_train_on_held_out_session(self) -> None:
        snaps = _stint(11, "Alpha", 14, 80_000) + _stint(22, "Beta", 14, 91_000)
        samples = build_samples(snaps)
        loro = run_residual_loro(samples)
        self.assertEqual(loro["n_folds"], 2)
        held = {fold["test_session_uid"] for fold in loro["per_race"]}
        self.assertEqual(held, {"11", "22"})
        for fold in loro["per_race"]:
            self.assertNotIn(fold["test_session_uid"], fold["train_session_uids"])
            self.assertGreater(fold["n"], 0)

    def test_evaluate_split_rejects_session_overlap(self) -> None:
        snaps = _stint(11, "Alpha", 14, 80_000)
        samples = build_samples(snaps)
        with self.assertRaises(AssertionError):
            evaluate_residual_split(
                samples,
                samples,
                split_label="bad",
                test_session_uid=11,
                test_track="Alpha",
            )


class LivePathGuardTests(unittest.TestCase):
    def test_residual_module_does_not_import_live_stack(self) -> None:
        src = (BACKEND / "telemetry" / "residual_models.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
        forbidden = {
            "telemetry.decision_engine",
            "telemetry.live_race_engineer",
            "telemetry.strategy_model",
            "telemetry.strategy_sim",
            "telemetry.radio_importance",
            "telemetry.radio_voice",
            "telemetry.radio_orchestrator",
        }
        self.assertFalse(imported & forbidden)

    def test_decision_engine_still_defaults_to_naive_scoring(self) -> None:
        self.assertTrue(str(ENGINE_VERSION).startswith("phase4_de_"))
        self.assertEqual(EngineConfig().mode_prediction_source, MODE_SOURCE_NAIVE)
        self.assertTrue(callable(decide))


class ArtifactIsolationTests(unittest.TestCase):
    def test_write_residual_dir_does_not_touch_legacy_or_full_corpus(self) -> None:
        legacy = models_dir() / "metrics.json"
        full = models_dir() / "eval_full_corpus_2026-11-10" / "metrics.json"
        before_legacy = legacy.read_bytes() if legacy.exists() else None
        before_full = full.read_bytes() if full.exists() else None
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "eval_residual"
            write_residual_eval_dir(
                out,
                {
                    "generated_utc": "test",
                    "loro": {
                        "n_folds": 0,
                        "aggregate": {"n": 0, "models": {}},
                        "per_race": [],
                        "win_counts": {"beats_zero_residual_reconstructed": {}},
                        "promotion": {
                            "candidate_model": "ridge",
                            "eligible_for_independent_validation": False,
                            "eligible_for_live_deployment": False,
                        },
                    },
                    "dataset": {"n_residual_rows": 0},
                    "published_phase4_loro_lap": {},
                    "paired_comparison_valid": False,
                },
                {"n_residual_rows": 0, "n_sessions": 0},
            )
            self.assertTrue((out / "metrics.json").exists())
            self.assertTrue((out / "dataset.json").exists())
            self.assertTrue((out / "run_manifest.json").exists())
            self.assertTrue((out / "SUMMARY.md").exists())
        after_legacy = legacy.read_bytes() if legacy.exists() else None
        after_full = full.read_bytes() if full.exists() else None
        self.assertEqual(before_legacy, after_legacy)
        self.assertEqual(before_full, after_full)

    def test_refuses_to_write_into_phase4_root(self) -> None:
        with self.assertRaises(AssertionError):
            write_residual_eval_dir(models_dir(), {"loro": {}}, {})


if __name__ == "__main__":
    unittest.main()
