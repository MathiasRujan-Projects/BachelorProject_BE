"""Driver DNA v1: selection, scoring, archetypes, persistence. No production DB writes."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.driver_dna import (  # noqa: E402
    ARCHETYPE_AGGRESSIVE,
    ARCHETYPE_INSUFFICIENT,
    ARCHETYPE_MIXED,
    DEFAULT_SESSION_UIDS,
    SCHEMA_VERSION,
    build_profile,
    determine_archetype,
    extract_session_features,
    intensity,
    is_green_row,
    leave_one_race_out,
    load_preferences,
    load_profile,
    save_preferences,
    score_dimensions,
    write_artifacts,
    theil_sen_slope,
    validate_session_uids,
)
from telemetry.synthetic_race import SYNTHETIC_SESSION_BASE, is_synthetic_session_uid  # noqa: E402


def _lap(**kw: object) -> dict:
    row = {
        "session_uid": 1,
        "vehicle_idx": 21,
        "lap_number": 5,
        "lap_id": 5,
        "track": "Test",
        "track_id": 0,
        "first_seen_at": None,
        "session_type": 15,
        "total_laps_configured": 50,
        "game_version": 2026,
        "lap_time_ms": 90_000,
        "is_outlap": False,
        "is_inlap": False,
        "compound_at_start": 17,
        "tyre_age_at_start": 4,
        "fuel_at_start_kg": 70.0,
        "stint_id": 1,
        "lap_in_stint": 5,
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


def _race(uid: int, track: str, n: int = 24, *, throttle: float = 0.70, brake: float = 0.08, rms: float = 0.30, wear: float = 1.4, gap: float = 2000.0, compound: int = 17, compound2: int | None = 18, pos0: int = 8) -> dict:
    laps = []
    for i in range(1, n + 1):
        c = compound2 if compound2 and i > n // 2 else compound
        stint = 2 if compound2 and i > n // 2 else 1
        pit = i in (n // 2,)
        laps.append(
            _lap(
                session_uid=uid,
                lap_number=i,
                lap_id=i,
                track=track,
                lap_time_ms=None if pit else 88_000 + 80 * i,
                is_inlap=pit,
                pit_this_lap=pit,
                compound_at_start=c,
                tyre_age_at_start=(i - 1) if stint == 1 else i - n // 2,
                fuel_at_start_kg=80.0 - 1.1 * i,
                stint_id=stint,
                lap_in_stint=i if stint == 1 else i - n // 2,
                pct_full_throttle=throttle,
                pct_heavy_brake=brake,
                steering_smoothness_rms=rms,
                tyre_wear_delta_avg=wear,
                avg_delta_to_front_ms=gap,
                end_position=max(1, pos0 - i // 8),
                start_position=pos0,
            )
        )
    return extract_session_features(uid, laps)


class GreenFilterTests(unittest.TestCase):
    def test_green_excludes_pit_sc_damage(self) -> None:
        self.assertTrue(is_green_row(_lap()))
        self.assertFalse(is_green_row(_lap(lap_time_ms=None)))
        self.assertFalse(is_green_row(_lap(is_inlap=True)))
        self.assertFalse(is_green_row(_lap(pit_this_lap=True)))
        self.assertFalse(is_green_row(_lap(had_safety_car=True)))
        self.assertFalse(is_green_row(_lap(total_damage_delta=51.0)))
        self.assertFalse(is_green_row(_lap(tyre_wear_delta_avg=-2.0)))

    def test_intensity_is_not_raw_speed(self) -> None:
        slow = _lap(lap_time_ms=120_000, pct_full_throttle=0.9, pct_heavy_brake=0.2)
        fast = _lap(lap_time_ms=80_000, pct_full_throttle=0.4, pct_heavy_brake=0.04)
        self.assertGreater(intensity(slow), intensity(fast))


class SelectionTests(unittest.TestCase):
    def test_rejects_synthetic_and_wrong_counts(self) -> None:
        self.assertTrue(is_synthetic_session_uid(SYNTHETIC_SESSION_BASE - 1))
        with self.assertRaises(ValueError):
            validate_session_uids([SYNTHETIC_SESSION_BASE - 1] * 5)
        with self.assertRaises(ValueError):
            validate_session_uids(DEFAULT_SESSION_UIDS[:3])
        with self.assertRaises(ValueError):
            validate_session_uids(list(DEFAULT_SESSION_UIDS) + [1])
        with self.assertRaises(ValueError):
            validate_session_uids(list(DEFAULT_SESSION_UIDS[:5]) + [DEFAULT_SESSION_UIDS[0]])
        uids = validate_session_uids(DEFAULT_SESSION_UIDS)
        self.assertEqual(len(uids), 7)
        self.assertFalse(any(is_synthetic_session_uid(u) for u in uids))


class ScoringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.races = [
            _race(101, "Melbourne", throttle=0.82, brake=0.14, rms=0.45, wear=1.8, gap=400.0),
            _race(102, "Monaco", throttle=0.55, brake=0.05, rms=0.22, wear=1.1, gap=2500.0),
            _race(103, "Suzuka", throttle=0.70, brake=0.08, rms=0.30, wear=1.4, gap=900.0),
            _race(104, "Silverstone", throttle=0.72, brake=0.09, rms=0.28, wear=1.5, gap=800.0),
            _race(105, "Sakhir", throttle=0.74, brake=0.10, rms=0.32, wear=1.6, gap=700.0),
        ]

    def test_equal_race_weight_does_not_let_one_long_race_dominate(self) -> None:
        long = _race(201, "Monaco", n=70, throttle=0.95, brake=0.20, rms=0.60)
        short = [
            _race(202, "A", n=22, throttle=0.40, brake=0.04, rms=0.20),
            _race(203, "B", n=22, throttle=0.40, brake=0.04, rms=0.20),
            _race(204, "C", n=22, throttle=0.40, brake=0.04, rms=0.20),
            _race(205, "D", n=22, throttle=0.40, brake=0.04, rms=0.20),
        ]
        dims = score_dimensions([long] + short)
        self.assertTrue(dims["aggressiveness"]["available"])
        self.assertLess(dims["aggressiveness"]["presentation_score"], 80)

    def test_normalization_uses_documented_anchors(self) -> None:
        dims = score_dimensions(self.races)
        self.assertTrue(0 <= dims["aggressiveness"]["presentation_score"] <= 100)
        self.assertIn("100%", dims["aggressiveness"]["score_scale"])
        self.assertIsInstance(dims["aggressiveness"]["raw"]["median_pct_full_throttle"], float)

    def test_gap_zero_is_not_a_battle(self) -> None:
        leader = _race(301, "X", n=22, gap=0.0)
        self.assertIsNone(leader["metrics"]["close_frac"] or None if leader["metrics"]["close_frac"] == 0 else leader["metrics"]["close_frac"])
        # close_frac is 0.0 (no battles), which is valid coverage
        self.assertEqual(leader["metrics"]["close_frac"], 0.0)

    def test_theil_sen_recovers_slope(self) -> None:
        xs = [0.0, 1.0, 2.0, 3.0, 4.0]
        ys = [10.0, 12.0, 14.0, 16.0, 18.0]
        self.assertAlmostEqual(theil_sen_slope(xs, ys), 2.0)


class ArchetypeTests(unittest.TestCase):
    def _dims(self, **scores: float | None) -> dict:
        out = {}
        for key in ("aggressiveness", "smoothness", "consistency", "tyre_management", "racecraft", "adaptability"):
            val = scores.get(key)
            out[key] = {
                "available": val is not None,
                "presentation_score": val,
                "quality": "high" if val is not None else "unavailable",
                "warning": None,
            }
        return out

    def test_distinct_aggressive(self) -> None:
        arch = determine_archetype(self._dims(aggressiveness=78, smoothness=50, consistency=55, tyre_management=50, racecraft=40, adaptability=40))
        self.assertEqual(arch["primary"], ARCHETYPE_AGGRESSIVE)

    def test_mixed_when_close(self) -> None:
        arch = determine_archetype(self._dims(aggressiveness=60, smoothness=58, consistency=57, tyre_management=50, racecraft=40, adaptability=40))
        self.assertEqual(arch["primary"], ARCHETYPE_MIXED)

    def test_insufficient_data(self) -> None:
        arch = determine_archetype(self._dims(aggressiveness=70, smoothness=None, consistency=None, tyre_management=None, racecraft=None, adaptability=None))
        self.assertEqual(arch["primary"], ARCHETYPE_INSUFFICIENT)

    def test_adaptive_not_from_other_three_being_similar(self) -> None:
        arch = determine_archetype(self._dims(aggressiveness=58, smoothness=57, consistency=56, tyre_management=55, racecraft=None, adaptability=None))
        self.assertNotEqual(arch["primary"], "Adaptive Driver")
        self.assertEqual(arch["primary"], ARCHETYPE_MIXED)


class StabilityTests(unittest.TestCase):
    def test_loro_records_archetype_changes(self) -> None:
        races = [
            _race(401, "A", throttle=0.85, brake=0.16, rms=0.50),
            _race(402, "B", throttle=0.84, brake=0.15, rms=0.48),
            _race(403, "C", throttle=0.83, brake=0.15, rms=0.47),
            _race(404, "D", throttle=0.40, brake=0.04, rms=0.20),
            _race(405, "E", throttle=0.41, brake=0.04, rms=0.21),
        ]
        out = leave_one_race_out(races)
        self.assertEqual(out["protocol"], "leave_one_race_out")
        self.assertEqual(len(out["folds"]), 5)
        self.assertIn("score_ranges", out)


class PersistenceTests(unittest.TestCase):
    def test_missing_profile_is_available_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = load_profile(Path(tmp))
            self.assertFalse(out["available"])
            self.assertEqual(out["reason"], "not_generated")

    def test_preferences_roundtrip_does_not_claim_voice_is_live(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            saved = save_preferences({"voice": "female", "radio_style": "minimal", "push_to_talk": True}, backend=root)
            self.assertEqual(saved["voice"]["value"], "female")
            self.assertEqual(saved["voice"]["status"], "unavailable")
            self.assertFalse(saved["live_engineer_affected"])
            loaded = load_preferences(root)
            self.assertEqual(loaded["radio_style"]["value"], "minimal")
            self.assertTrue(loaded["push_to_talk"]["enabled"])

    def test_profile_json_schema_version(self) -> None:
        races = [
            _race(501, "A"),
            _race(502, "B"),
            _race(503, "C"),
            _race(504, "D"),
            _race(505, "E"),
        ]
        profile = build_profile(races)
        self.assertEqual(profile["schema_version"], SCHEMA_VERSION)
        self.assertFalse(profile["live_strategy_affected"])
        self.assertTrue(profile["available"])
        self.assertEqual(len(profile["session_uids"]), 5)

    def test_atomic_preference_write_leaves_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_preferences({"voice": "female"}, backend=root)
            path = root / "models" / "phase7" / "engineer_preferences.json"
            self.assertTrue(path.exists())
            self.assertFalse(path.with_name(path.name + ".tmp").exists())
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["voice"]["value"], "female")
            self.assertEqual(data["voice"]["status"], "unavailable")

    def test_concurrent_preference_writes_remain_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            voices = ["male", "female"] * 8

            def one(v: str) -> None:
                save_preferences({"voice": v, "radio_style": "balanced"}, backend=root)

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(one, voices))
            path = root / "models" / "phase7" / "engineer_preferences.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn(data["voice"]["value"], ("male", "female"))
            self.assertFalse(path.with_name(path.name + ".tmp").exists())

    def test_write_artifacts_roundtrip(self) -> None:
        races = [
            _race(601, "A"),
            _race(602, "B"),
            _race(603, "C"),
            _race(604, "D"),
            _race(605, "E"),
        ]
        profile = build_profile(races)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_artifacts(profile, races, profile["stability"], backend=root)
            loaded = load_profile(root)
            self.assertTrue(loaded["available"])
            self.assertEqual(loaded["session_uids"], profile["session_uids"])
            self.assertEqual(loaded["dimensions"]["aggressiveness"]["presentation_score"], profile["dimensions"]["aggressiveness"]["presentation_score"])
            tmp_left = list((root / "models" / "phase7" / "driver_dna_v1").glob("*.tmp"))
            self.assertEqual(tmp_left, [])

    def test_rejects_non_object_preferences(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                save_preferences(["female"], backend=Path(tmp))  # type: ignore[arg-type]


class PlayerTelemetryTests(unittest.TestCase):
    def test_extract_uses_green_player_laps_only(self) -> None:
        laps = [_lap(lap_number=i, lap_id=i, tyre_age_at_start=i - 1, stint_id=1) for i in range(1, 22)]
        laps[0] = _lap(lap_number=1, lap_id=1, is_outlap=True, lap_time_ms=110_000)
        laps[10] = _lap(lap_number=11, lap_id=11, pit_this_lap=True, is_inlap=True, lap_time_ms=None)
        feat = extract_session_features(1, laps)
        self.assertGreaterEqual(feat["n_green_laps"], 18)
        self.assertLess(feat["n_green_laps"], 22)
        self.assertEqual(feat["vehicle_idx"], 21)


if __name__ == "__main__":
    unittest.main()
