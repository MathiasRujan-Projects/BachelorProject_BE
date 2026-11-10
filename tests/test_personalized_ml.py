"""Phase 7.2 personalized ML: causality, leakage, fallback, no production writes."""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.driver_dna import parse_uid  # noqa: E402
from telemetry.personalized_ml import (  # noqa: E402
    BEHAVIOR_FEATURES,
    FEATURES_B,
    HORIZONS,
    MIN_PROFILE_RACES,
    PACE_CLIP_MS,
    PHASE5_BASELINE,
    PROTECTED_PATHS,
    RaceBundle,
    ExperimentCorpus,
    ResidualCorrector,
    apply_corrector,
    artifact_dir,
    assert_earlier_only,
    attach_profile,
    behavior_feature_vector,
    chronological_races,
    collect_race_points,
    dump_corrector,
    evaluate_corpus,
    fit_corrector,
    load_corrector,
    profile_feature_vector,
    reconstruct_profile,
    recommend,
    select_profile_history,
    _eligible_dev_races,
)
from telemetry.race_state import LapSnapshot  # noqa: E402
from telemetry.strategy_model import FUEL_EFFECT_MS_PER_KG, _phase5_prediction, fit_prior  # noqa: E402
from telemetry.synthetic_race import SYNTHETIC_SESSION_BASE, is_synthetic_session_uid  # noqa: E402

BURN_KG = 1.5
FUEL0_KG = 100.0
PML = (BACKEND / "telemetry" / "personalized_ml.py").read_text(encoding="utf-8")
EVAL = (BACKEND / "telemetry" / "personalized_ml_eval.py").read_text(encoding="utf-8")


def _snap(
    uid: int,
    lap: int,
    track: str,
    *,
    base_ms: float = 80_000.0,
    slope_ms: float = 60.0,
    wear_rate: float = 1.2,
    compound: int = 18,
    throttle_extra: float = 0.0,
) -> LapSnapshot:
    age = lap - 1
    fuel_start = FUEL0_KG - BURN_KG * (lap - 1)
    fuel_end = fuel_start - BURN_KG
    fuel_mid = (fuel_start + fuel_end) / 2
    lap_ms = base_ms + FUEL_EFFECT_MS_PER_KG * fuel_mid + slope_ms * age + throttle_extra
    wear = wear_rate * age
    return LapSnapshot(
        session_uid=uid,
        vehicle_idx=21,
        lap_number=lap,
        track=track,
        lap_time_ms=int(round(lap_ms)),
        is_outlap=lap == 1,
        is_inlap=False,
        compound_at_start=compound,
        tyre_age_at_start=age,
        fuel_at_start_kg=fuel_start,
        fuel_at_end_kg=fuel_end,
        fuel_consumed_kg=BURN_KG,
        stint_id=1,
        lap_in_stint=lap,
        wear_avg_start=wear,
        wear_avg_end=wear + wear_rate,
        wear_delta_avg=wear_rate,
        pit_this_lap=False,
        end_position=3,
        weather=0,
        track_temperature=35,
        air_temperature=25,
    )


def _dna_lap(uid: int, lap: int, track: str, seen: datetime, **kw: object) -> dict:
    row = {
        "session_uid": uid,
        "vehicle_idx": 21,
        "lap_number": lap,
        "lap_id": lap,
        "track": track,
        "track_id": 0,
        "first_seen_at": seen,
        "session_type": 15,
        "total_laps_configured": 50,
        "game_version": 2026,
        "lap_time_ms": 90_000 + 80 * lap,
        "is_outlap": lap == 1,
        "is_inlap": False,
        "compound_at_start": 17 if lap <= 18 else 18,
        "tyre_age_at_start": lap - 1,
        "fuel_at_start_kg": 80.0 - 1.1 * lap,
        "stint_id": 1,
        "lap_in_stint": lap,
        "pit_this_lap": False,
        "had_safety_car": False,
        "pct_full_throttle": 0.70,
        "pct_heavy_brake": 0.08,
        "pct_coasting": 0.03,
        "steering_smoothness_rms": 0.30,
        "tyre_wear_delta_avg": 1.4,
        "tyre_wear_delta_fl": 1.4,
        "tyre_wear_delta_fr": 1.5,
        "tyre_wear_delta_rl": 1.3,
        "tyre_wear_delta_rr": 1.4,
        "fuel_consumed_kg": 1.2,
        "start_position": 8,
        "end_position": 8,
        "positions_gained": 0,
        "avg_delta_to_front_ms": 2_000.0,
        "avg_delta_to_leader_ms": 8_000.0,
        "total_damage_delta": 0.0,
        "rolling_mean_3_lap_ms": 90_100,
        "rolling_median_3_lap_ms": 90_000,
        "rolling_mean_5_lap_ms": 90_200,
        "pace_delta_from_stint_baseline_ms": 50.0,
    }
    row.update(kw)
    return row


def _bundle(
    uid: int,
    track: str,
    day: int,
    *,
    n: int = 36,
    throttle: float = 0.70,
    brake: float = 0.08,
    rms: float = 0.30,
    wear: float = 1.4,
    slope_ms: float = 60.0,
    extra_ms: float = 0.0,
    eligible: bool = True,
    synthetic: bool = False,
    in_development: bool = True,
) -> RaceBundle:
    seen = datetime(2026, 1, day, tzinfo=timezone.utc)
    snaps = [
        _snap(uid, i, track, slope_ms=slope_ms, wear_rate=wear, throttle_extra=extra_ms)
        for i in range(1, n + 1)
    ]
    laps = [
        _dna_lap(
            uid,
            i,
            track,
            seen,
            pct_full_throttle=throttle,
            pct_heavy_brake=brake,
            steering_smoothness_rms=rms,
            tyre_wear_delta_avg=wear,
            lap_time_ms=None if i == 1 else 88_000 + 80 * i,
            is_outlap=i == 1,
        )
        for i in range(1, n + 1)
    ]
    return RaceBundle(
        session_uid=uid,
        track=track,
        first_seen_at=seen.isoformat(),
        player_vehicle_idx=21,
        eligible=eligible,
        synthetic=synthetic,
        in_development=in_development,
        eligibility_reasons=[] if eligible else ["forced"],
        snapshots_all=snaps,
        snapshots_player=snaps,
        player_laps=laps,
        n_green=sum(1 for r in laps if r.get("lap_time_ms") is not None and not r.get("is_outlap")),
        compounds=["C4", "C3"],
    )


def _corpus(n_races: int = 7) -> ExperimentCorpus:
    tracks = ["Melbourne", "Monaco", "Suzuka", "Silverstone", "Sakhir", "Spa", "Singapore", "Austin"]
    races = []
    for i in range(n_races):
        races.append(
            _bundle(
                1000 + i,
                tracks[i],
                i + 1,
                throttle=0.55 + 0.04 * i,
                rms=0.22 + 0.03 * i,
                wear=1.1 + 0.08 * i,
                extra_ms=20.0 * i,
            )
        )
    return ExperimentCorpus(races=list(reversed(races)), development_uids=[r.session_uid for r in races])


class ChronologyTests(unittest.TestCase):
    def test_orders_by_first_seen_then_uid(self) -> None:
        corpus = _corpus(4)
        ordered = chronological_races(corpus.races)
        times = [r.first_seen_at for r in ordered]
        self.assertEqual(times, sorted(times))
        self.assertEqual([r.session_uid for r in ordered], [1000, 1001, 1002, 1003])

    def test_future_history_raises(self) -> None:
        a, b = _corpus(2).races
        # corpus helper reversed the list; chronological restores order
        ordered = chronological_races([a, b])
        with self.assertRaises(AssertionError):
            assert_earlier_only(ordered[0], [ordered[1]])


class CausalFeatureTests(unittest.TestCase):
    def test_behavior_window_does_not_read_future_laps(self) -> None:
        race = _bundle(7, "Test", 1, n=12)
        # Distinct future throttle on lap 8+.
        for row in race.player_laps:
            row["pct_full_throttle"] = 0.10 if int(row["lap_number"]) <= 6 else 0.99
        current = race.snapshots_player[5]  # lap 6
        seen = [s for s in race.snapshots_player if s.lap_number <= 6]
        bmap = {int(r["lap_number"]): r for r in race.player_laps}
        feats = behavior_feature_vector(current, seen, bmap)
        self.assertAlmostEqual(feats["throttle_full_pct"], 0.10, places=6)
        self.assertNotAlmostEqual(feats["throttle_full_pct"] or 0.0, 0.99)

    def test_missing_inputs_set_missing_flag(self) -> None:
        race = _bundle(8, "Test", 1, n=10)
        current = race.snapshots_player[4]
        seen = race.snapshots_player[:5]
        feats = behavior_feature_vector(current, seen, {})
        self.assertEqual(feats["missing_behavior"], 1.0)
        self.assertIsNone(feats["throttle_full_pct"])


class ProfileLeakageTests(unittest.TestCase):
    def test_requires_five_earlier_races(self) -> None:
        races = chronological_races(_corpus(4).races)
        self.assertIsNone(select_profile_history(races[:4]))
        self.assertLess(len(races[:4]), MIN_PROFILE_RACES)

    def test_profile_uses_earlier_races_only(self) -> None:
        races = chronological_races(_corpus(7).races)
        target = races[5]
        earlier = races[:5]
        profile = reconstruct_profile(earlier, target)
        self.assertIsNotNone(profile)
        parsed = {parse_uid(u) for u in profile["session_uids"]}
        self.assertNotIn(target.session_uid, parsed)
        self.assertTrue(parsed.issubset({r.session_uid for r in earlier}))
        self.assertGreaterEqual(profile["n_races"], MIN_PROFILE_RACES)
        self.assertLessEqual(profile["n_races"], 7)

    def test_does_not_include_later_sessions(self) -> None:
        races = chronological_races(_corpus(7).races)
        profile = reconstruct_profile(races[:5], races[5])
        parsed = {parse_uid(u) for u in profile["session_uids"]}
        self.assertTrue(parsed.isdisjoint({r.session_uid for r in races[5:]}))

    def test_stored_json_loader_is_never_called(self) -> None:
        with patch("telemetry.driver_dna.load_profile") as mocked:
            evaluate_corpus(_corpus(6))
            mocked.assert_not_called()


class PreprocessBoundaryTests(unittest.TestCase):
    def test_scaler_fit_on_training_rows_only(self) -> None:
        train = []
        for i in range(30):
            train.append(
                type("P", (), {})()
            )
        # Use real EvalPoints via collect + attach
        races = chronological_races(_corpus(3).races)
        prior = fit_prior(races[0].snapshots_all)
        pts = collect_race_points(races[1], prior, (1,))
        for i, p in enumerate(pts):
            p.behavior["throttle_full_pct"] = 0.80 + 0.01 * (i % 8)
            p.profile = {k: 50.0 for k in profile_feature_vector(None)}
        corr = fit_corrector(pts, approach="B", target="pace", horizon=1, feature_names=FEATURES_B)
        self.assertFalse(corr.fallback)
        self.assertIn("throttle_full_pct", corr.used_features)
        idx = list(corr.used_features).index("throttle_full_pct")
        expected = 0.80 + 0.01 * (sum(i % 8 for i in range(len(pts))) / len(pts))
        self.assertAlmostEqual(corr.scaler_mean[idx], expected, delta=1e-6)


class SyntheticExclusionTests(unittest.TestCase):
    def test_synthetic_uid_helper(self) -> None:
        self.assertTrue(is_synthetic_session_uid(SYNTHETIC_SESSION_BASE))

    def test_synthetic_races_dropped_from_eval(self) -> None:
        real = _corpus(3).races
        fake = _bundle(int(SYNTHETIC_SESSION_BASE), "Barcelona", 9, synthetic=True, eligible=False)
        corpus = ExperimentCorpus(races=real + [fake], development_uids=[r.session_uid for r in real])
        keep = _eligible_dev_races(corpus)
        self.assertFalse(any(r.synthetic for r in keep))
        self.assertFalse(any(is_synthetic_session_uid(r.session_uid) for r in keep))


class Phase5FidelityTests(unittest.TestCase):
    def test_baseline_is_unmodified_phase5_v2(self) -> None:
        self.assertEqual(PHASE5_BASELINE, "phase5_v2")

    def test_points_match_phase5_prediction_function(self) -> None:
        races = chronological_races(_corpus(2).races)
        prior = fit_prior(races[0].snapshots_all)
        pts = collect_race_points(races[1], prior, (1,))
        self.assertGreater(len(pts), 5)
        hist = sorted(races[1].snapshots_player, key=lambda s: s.lap_number)
        by_lap = {s.lap_number: s for s in hist}
        pt = pts[0]
        current = next(s for s in hist if s.lap_number == pt.lap_number)
        seen = [s for s in hist if s.lap_number <= current.lap_number]
        p5 = _phase5_prediction(current, seen, prior, 1)
        self.assertAlmostEqual(pt.phase5_mean_lap_ms, float(p5["cum_time_ms"]), places=6)

    def test_prior_rejects_target_session(self) -> None:
        race = _bundle(3, "Z", 1)
        prior = fit_prior(race.snapshots_all)
        with self.assertRaises(AssertionError):
            collect_race_points(race, prior, (1,))


class MatchedEvalTests(unittest.TestCase):
    def test_evaluate_marks_cd_unavailable_until_five_races(self) -> None:
        results = evaluate_corpus(_corpus(7))
        folds = results["fold_meta"]
        early = [f for f in folds if not f["cd_available"]]
        late = [f for f in folds if f["cd_available"]]
        self.assertGreaterEqual(len(early), 1)
        self.assertGreaterEqual(len(late), 1)
        for f in late:
            self.assertGreaterEqual(f["n_profile_races"], MIN_PROFILE_RACES)
            self.assertNotIn(f["session_uid"], f.get("profile_uids") or [])

    def test_matched_rows_share_targets(self) -> None:
        results = evaluate_corpus(_corpus(7))
        matched = results["pace"]["1"]["abcd_matched"]
        self.assertEqual(matched["A"]["n"], matched["B"]["n"])
        self.assertEqual(matched["A"]["n"], matched["C"]["n"])
        self.assertEqual(matched["A"]["n"], matched["D"]["n"])
        self.assertGreater(matched["A"]["n"], 0)

    def test_insufficient_history_falls_back_without_inventing_profile(self) -> None:
        results = evaluate_corpus(_corpus(3))
        self.assertEqual(results["n_cd_folds"], 0)
        rec = recommend(results)
        self.assertIn(rec["choice"], (1, 2, 3, 4))


class UnitAndSerializeTests(unittest.TestCase):
    def test_pace_correction_is_clipped_ms(self) -> None:
        class Huge:
            fallback = False
            used_features = ("throttle_full_pct",)
            feature_names = ("throttle_full_pct",)

            def predict(self, X):
                import numpy as np

                return np.array([10_000.0])

        corr = ResidualCorrector(
            approach="B",
            target="pace",
            horizon=1,
            feature_names=("throttle_full_pct",),
            used_features=("throttle_full_pct",),
            pipeline=Huge(),
            n_train=40,
            clip=PACE_CLIP_MS,
            identifiability={},
            intercept=0.0,
            coefficients={},
            scaler_mean=[],
            scaler_scale=[],
        )
        pred = corr.predict(__import__("numpy").array([[0.7]]))
        self.assertAlmostEqual(float(pred[0]), PACE_CLIP_MS)

    def test_joblib_roundtrip(self) -> None:
        races = chronological_races(_corpus(3).races)
        prior = fit_prior(races[0].snapshots_all + races[1].snapshots_all)
        pts = attach_profile(collect_race_points(races[2], prior, (1,)), None)
        for p in pts:
            p.profile = {k: 50.0 for k in profile_feature_vector(None)}
        corr = fit_corrector(pts, approach="B", target="pace", horizon=1, feature_names=FEATURES_B)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "corr.joblib"
            dump_corrector(corr, path)
            loaded = load_corrector(path)
            x = {name: 0.5 for name in BEHAVIOR_FEATURES}
            self.assertAlmostEqual(apply_corrector(corr, x), apply_corrector(loaded, x), places=6)


class ProductionGuardTests(unittest.TestCase):
    def test_source_has_no_dml(self) -> None:
        blob = (PML + "\n" + EVAL).upper()
        for needle in ("INSERT INTO", "UPDATE LAP", "DELETE FROM", "DROP TABLE"):
            self.assertNotIn(needle, blob)
        self.assertNotRegex(PML, r"load_profile\(")

    def test_artifact_dir_is_phase7_experiment(self) -> None:
        path = artifact_dir(BACKEND)
        self.assertEqual(path.name, "personalized_ml_v1")
        self.assertIn("phase7", path.parts)
        self.assertFalse((path / "active.json").exists())

    def test_protected_paths_include_ns1_and_dna(self) -> None:
        joined = " ".join(PROTECTED_PATHS)
        self.assertIn("ns1", joined)
        self.assertIn("driver_dna_v1", joined)
        self.assertIn("active.json", joined)

    def test_evaluate_does_not_create_active_json(self) -> None:
        before = (BACKEND / "models" / "phase6" / "next_stint" / "active.json").exists()
        evaluate_corpus(_corpus(6))
        after = (BACKEND / "models" / "phase6" / "next_stint" / "active.json").exists()
        self.assertEqual(before, after)
        self.assertFalse(after)


class EndToEndSyntheticTests(unittest.TestCase):
    def test_recommendation_is_one_of_four(self) -> None:
        results = evaluate_corpus(_corpus(7))
        rec = recommend(results)
        self.assertIn(rec["choice"], (1, 2, 3, 4))
        self.assertFalse(results["independent_confirmation"])
        self.assertEqual(results["phase5_baseline"], "phase5_v2")
        self.assertIn("1", results["pace"])
        self.assertIn("1", results["wear"])


if __name__ == "__main__":
    unittest.main()
