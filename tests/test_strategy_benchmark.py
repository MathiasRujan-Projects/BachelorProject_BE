"""Evaluation-only Phase 5 strategy benchmark: causality, identities, residuals, no promotion."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.pit_window import Calibration  # noqa: E402
from telemetry.pit_window_study import ENGINEER_MODELS, calibrate, evaluate_policy  # noqa: E402
from telemetry.strategy_benchmark import (  # noqa: E402
    PRODUCTION_PATHS,
    VARIANTS,
    VARIANT_KEYS,
    calibration_coverage,
    collect_causal_pace,
    evaluate_uncalibrated,
    paired_extended,
    production_fingerprint,
    stint_ols_residuals,
    summarise_causal_pace,
    window_prediction,
    write_artifacts,
)
from telemetry.strategy_model import fit_prior, forecast, horizon_target  # noqa: E402
from telemetry.strategy_sim import engineer_model_name  # noqa: E402
from tests.test_strategy_model import _race  # noqa: E402


def _cal(threshold_ms: float | None = 800.0) -> Calibration:
    return Calibration(
        u_ms=[100.0] * 8,
        n=[40] * 8,
        box_threshold_ms=threshold_ms,
        train_session_uids=["train-only"],
        engineer_model="phase5_v2",
    )


def _lap(n: int, tyre_age: float, engineer: dict, judge: dict, **extra) -> dict:
    row = {"lap": n, "tyre_age": tyre_age, "base": engineer, "judge": judge}
    row.update(extra)
    return row


def _curve(now: int, later: int, c_now: float, c_later: float, c_none: float | None = None) -> dict:
    out = {str(now): c_now, str(later): c_later}
    if c_none is not None:
        out["none"] = c_none
    return out


def _replay_race(uid: str, idx: int, track: str, laps: list[dict], in_lap: int = 20, total: int = 40) -> dict:
    return {
        "session_uid": uid,
        "race_index": idx,
        "track": track,
        "total_laps": total,
        "stints": [
            {
                "in_lap": in_lap,
                "compound_from": 18,
                "compound_to": 17,
                "laps": laps,
            }
        ],
    }


def _identical_models(engineer: dict) -> dict:
    return {
        "base": engineer,
        "base_fpr": dict(engineer),
        "base_ns1": dict(engineer),
        "base_ns1_fpr": dict(engineer),
    }


class IdentityTests(unittest.TestCase):
    def test_abcd_keys_match_engineer_model_names(self) -> None:
        self.assertEqual(VARIANTS["A"]["key"], "base")
        self.assertEqual(VARIANTS["B"]["key"], "base_fpr")
        self.assertEqual(VARIANTS["C"]["key"], "base_ns1")
        self.assertEqual(VARIANTS["D"]["key"], "base_ns1_fpr")
        self.assertEqual(VARIANTS["A"]["engineer_model"], ENGINEER_MODELS["base"])
        self.assertEqual(VARIANTS["B"]["engineer_model"], ENGINEER_MODELS["base_fpr"])
        self.assertEqual(VARIANTS["C"]["engineer_model"], ENGINEER_MODELS["base_ns1"])
        self.assertEqual(VARIANTS["D"]["engineer_model"], ENGINEER_MODELS["base_ns1_fpr"])
        self.assertNotIn("learned", VARIANTS["B"]["engineer_model"])
        self.assertEqual(engineer_model_name(None, None), "phase5_v2")

    def test_identical_curves_give_identical_regret(self) -> None:
        eng = _curve(12, 18, 100_000.0, 110_000.0, 130_000.0)
        judge = _curve(12, 18, 100_000.0, 90_000.0, 130_000.0)
        models = _identical_models(eng)
        laps = [_lap(n, 8.0, eng, judge, **models) for n in range(10, 16)]
        races = [_replay_race("s1", 1, "T", laps, in_lap=20)]
        out = evaluate_uncalibrated(races)
        regrets = [out[v]["regret_mean_s"] for v in VARIANTS]
        self.assertTrue(all(r == regrets[0] for r in regrets))
        stops = [out[v]["per_stint"][0]["policy_stop"] for v in VARIANTS]
        self.assertTrue(all(s == stops[0] for s in stops))


class RegretTests(unittest.TestCase):
    def test_regret_is_judge_cost_of_policy_stop_minus_best(self) -> None:
        # Engineer thinks boxing now (lap 11) is cheapest; judge prefers lap 18.
        eng = _curve(11, 18, 80_000.0, 90_000.0, 120_000.0)
        judge = _curve(11, 18, 100_000.0, 90_000.0, 120_000.0)
        laps = [_lap(10, 8.0, eng, judge, **_identical_models(eng))]
        races = [_replay_race("s1", 1, "T", laps, in_lap=20, total=40)]
        res = evaluate_policy(races, lambda r: None, key="base", judge="judge")
        self.assertEqual(res["per_stint"][0]["policy_stop"], 11)
        self.assertEqual(res["per_stint"][0]["judge_best_lap"], 18)
        self.assertAlmostEqual(res["per_stint"][0]["regret_s"], 10.0)
        self.assertEqual(res["unnecessary_box_calls"], 1)


class CalibrationExclusionTests(unittest.TestCase):
    def test_missing_threshold_marks_race_unavailable(self) -> None:
        eng = _curve(12, 20, 100.0, 110.0, 200.0)
        judge = _curve(12, 20, 100.0, 90.0, 200.0)
        models = _identical_models(eng)
        early = [_lap(n, 8.0, eng, judge, **models) for n in range(8, 12)]
        late = [_lap(n, 8.0, eng, judge, **models) for n in range(8, 12)]
        races = [
            _replay_race("early", 1, "A", early),
            _replay_race("late", 2, "B", late),
        ]
        real_cal = _cal(800.0)

        class Fake:
            def __init__(self, mapping):
                self.mapping = mapping

            def __call__(self, race):
                return self.mapping[race["session_uid"]]

        with mock.patch("telemetry.strategy_benchmark.chrono_for") as chrono:
            chrono.side_effect = lambda races_arg, key, judge="judge": Fake(
                {"early": None if key == "base_ns1" else real_cal, "late": real_cal}
            )
            cov = calibration_coverage(races, VARIANT_KEYS)
        self.assertEqual(cov["n_eligible"], 1)
        self.assertEqual(cov["eligible_uids"], ["late"])
        self.assertEqual(cov["n_unavailable"], 1)
        self.assertIn("base_ns1", cov["unavailable"][0]["missing_keys"])

    def test_calibrate_train_uids_exclude_held_out_race(self) -> None:
        def many_laps(uid_prefix: str) -> list[dict]:
            laps = []
            for n in range(8, 28):
                # Later stops look cheaper as the stint ages, then worse — gives delay pairs.
                now = n + 1
                later = n + 6
                pred_delay = 500.0 * (n - 15)
                eng = {
                    str(now): 1_000_000.0,
                    str(later): 1_000_000.0 + pred_delay,
                    "none": 1_200_000.0,
                }
                judge = {
                    str(now): 1_000_000.0,
                    str(later): 1_000_000.0 + pred_delay - 200.0,
                    "none": 1_200_000.0,
                }
                laps.append(_lap(n, float(n - 5), eng, judge, **_identical_models(eng)))
            return laps

        races = [
            _replay_race("r1", 1, "A", many_laps("r1"), in_lap=30, total=50),
            _replay_race("r2", 2, "B", many_laps("r2"), in_lap=30, total=50),
            _replay_race("held", 3, "C", many_laps("held"), in_lap=30, total=50),
        ]
        cal = calibrate(races[:2], "base")
        self.assertNotIn("held", cal.train_session_uids)
        self.assertIn("r1", cal.train_session_uids)
        self.assertIn("r2", cal.train_session_uids)


class CausalTests(unittest.TestCase):
    def test_forecast_ignores_future_history_rows(self) -> None:
        prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C") + _race(4, "D"))
        test = _race(9, "Z")
        current = test[14]
        a = forecast(current, test, prior, horizons=(1, 3, 5))
        b = forecast(current, test[:15], prior, horizons=(1, 3, 5))
        mutated = test[:15] + _race(9, "Z", slope_ms=900.0)[15:]
        c = forecast(current, mutated, prior, horizons=(1, 3, 5))
        self.assertEqual(a, b)
        self.assertEqual(a, c)

    def test_window_prediction_matches_aligned_observed_window(self) -> None:
        prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C") + _race(4, "D"))
        test = _race(9, "Z", slope_ms=60.0)
        current = test[14]  # lap 15
        by_lap = {s.lap_number: s for s in test}
        for h in (1, 3, 5):
            pred = window_prediction(current, test, prior, h)
            tgt = horizon_target(current, by_lap, h)
            self.assertIsNotNone(pred)
            self.assertIsNotNone(tgt)
            self.assertAlmostEqual(pred["cum_ms"], tgt.cum_time_ms, delta=float(h))
            self.assertAlmostEqual(pred["mean_ms"], tgt.cum_time_ms / h, delta=1.0)

    def test_horizon_target_rejects_pit_and_uses_only_future_laps_as_labels(self) -> None:
        laps = _race(9, "Z", n=30, pit_after=20)
        by_lap = {s.lap_number: s for s in laps}
        self.assertIsNotNone(horizon_target(by_lap[10], by_lap, 5))
        self.assertIsNone(horizon_target(by_lap[16], by_lap, 5))  # window hits the in-lap
        pred = window_prediction(by_lap[16], laps, fit_prior(_race(1, "A") + _race(2, "B")), 5)
        self.assertIsNotNone(pred)  # prediction still exists; the target does not

    def test_collect_causal_pace_excludes_held_out_session_from_prior(self) -> None:
        snaps = [
            *_race(1, "A", slope_ms=70.0, jitter_ms=50.0),
            *_race(2, "B", slope_ms=80.0, jitter_ms=50.0),
            *_race(3, "C", slope_ms=90.0, jitter_ms=50.0),
        ]
        rows = collect_causal_pace(snaps, horizons=(1, 3, 5))
        self.assertTrue(rows)
        self.assertEqual(sorted({r["horizon"] for r in rows}), [1, 3, 5])
        n1 = sum(1 for r in rows if r["horizon"] == 1)
        n3 = sum(1 for r in rows if r["horizon"] == 3)
        n5 = sum(1 for r in rows if r["horizon"] == 5)
        self.assertGreaterEqual(n1, n3)
        self.assertGreaterEqual(n3, n5)
        summary = summarise_causal_pace(rows)
        self.assertGreater(summary["1"]["n_windows"], 0)
        self.assertGreater(summary["5"]["n_windows"], 0)


class ResidualTests(unittest.TestCase):
    def test_in_sample_residuals_match_known_jitter_scale(self) -> None:
        hist = _race(9, "Z", n=25, slope_ms=60.0, jitter_ms=400.0)
        rows = stint_ols_residuals(hist)
        self.assertEqual(len(rows), 1)
        # Alternating ±400 ms around a linear trend. MAE of |±400| is 400; MAD is 400.
        self.assertGreater(rows[0]["n_clean"], 8)
        self.assertAlmostEqual(rows[0]["residual_mae_ms"], 400.0, delta=5.0)
        self.assertAlmostEqual(rows[0]["residual_mad_ms"], 400.0, delta=5.0)
        self.assertTrue(rows[0]["in_sample"])


class PromotionGuardTests(unittest.TestCase):
    def test_write_artifacts_does_not_create_active_files_or_change_production(self) -> None:
        eng = _curve(12, 18, 100_000.0, 110_000.0, 130_000.0)
        judge = _curve(12, 18, 100_000.0, 90_000.0, 130_000.0)
        models = _identical_models(eng)
        laps = [_lap(n, 8.0, eng, judge, **models) for n in range(10, 16)]
        races = [_replay_race("s1", 1, "T", laps)]
        uncal = evaluate_uncalibrated(races)
        payload = {
            "comparison": {
                "variants": VARIANTS,
                "dataset": {"replay_races": 1},
                "recommendation": {
                    "choice": "A",
                    "label": "Keep Phase 5 v2 unchanged",
                    "why": "test",
                    "evidence_source": "uncalibrated",
                    "promote": False,
                    "next_implementation": "none",
                },
            },
            "uncalibrated": uncal,
            "calibrated_matched": {"available": False, "reason": "synthetic", "coverage": {}, "policies": {}},
            "production_v1_leaky": {"available": False, "reason": "synthetic"},
            "prediction_errors": {"slope": {}, "fresh": {}},
            "recommendation": {
                "choice": "A",
                "label": "Keep Phase 5 v2 unchanged",
                "why": "test",
                "evidence_source": "uncalibrated",
                "paired_uncalibrated_vs_A": {},
                "paired_calibrated_matched_vs_A": {},
                "next_implementation": "none",
            },
            "dataset": {
                "replay_races": 1,
                "replay_stints": 1,
                "replay_decision_laps": 6,
                "next_stint_transitions": 0,
                "next_stint_sessions": 0,
                "replay_tracks": ["T"],
                "note": "test",
            },
            "driver_variability": None,
            "per_stint": [],
            "fingerprint_before": production_fingerprint(BACKEND),
        }
        before = production_fingerprint(BACKEND)
        ns_active = BACKEND / "models" / "phase6" / "next_stint" / "active.json"
        fp_active = BACKEND / "models" / "phase6" / "fresh_pace" / "active.json"
        self.assertFalse(ns_active.exists())
        self.assertFalse(fp_active.exists())
        with tempfile.TemporaryDirectory() as tmp:
            write_artifacts(payload, Path(tmp), BACKEND)
            self.assertTrue((Path(tmp) / "comparison.json").exists())
            self.assertTrue((Path(tmp) / "SUMMARY.md").exists())
            self.assertTrue((Path(tmp) / "run_manifest.json").exists())
            manifest = json.loads((Path(tmp) / "run_manifest.json").read_text(encoding="utf-8"))
            self.assertFalse(manifest["promotion"]["attempted"])
            self.assertFalse(manifest["promotion"]["next_stint_active_exists"])
            self.assertFalse(manifest["promotion"]["fresh_pace_active_exists"])
        after = production_fingerprint(BACKEND)
        self.assertEqual(before, after)
        self.assertFalse(ns_active.exists())
        self.assertFalse(fp_active.exists())
        self.assertEqual(json.loads((BACKEND / "models" / "phase6" / "pit_window" / "active.json").read_text())["active"], "v1")

    def test_paired_extended_negative_means_b_better(self) -> None:
        a = {
            "per_stint": [
                {"session_uid": "1", "track": "A", "in_lap": 10, "regret_s": 5.0},
                {"session_uid": "2", "track": "B", "in_lap": 12, "regret_s": 4.0},
            ]
        }
        b = {
            "per_stint": [
                {"session_uid": "1", "track": "A", "in_lap": 10, "regret_s": 1.0},
                {"session_uid": "2", "track": "B", "in_lap": 12, "regret_s": 2.0},
            ]
        }
        p = paired_extended(a, b, seed=0)
        self.assertEqual(p["direction"], "b_better")
        self.assertAlmostEqual(p["mean_diff_s"], -3.0)
        self.assertEqual(p["n_stints"], 2)
        self.assertEqual(p["n_races"], 2)


class FingerprintTests(unittest.TestCase):
    def test_production_paths_include_live_strategy_and_active_files(self) -> None:
        names = " ".join(PRODUCTION_PATHS)
        self.assertIn("live_race_engineer.py", names)
        self.assertIn("pit_window/active.json", names)
        self.assertIn("decision_engine.py", names)
        fp = production_fingerprint(BACKEND)
        self.assertIsNotNone(fp["models/phase6/pit_window/active.json"])
        self.assertEqual(
            fp["models/phase6/pit_window/active.json"],
            hashlib.sha256((BACKEND / "models/phase6/pit_window/active.json").read_bytes()).hexdigest(),
        )


if __name__ == "__main__":
    unittest.main()
