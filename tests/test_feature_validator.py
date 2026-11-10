"""PHASE 2.1 validation rules. Integration hits Timescale when reachable."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.feature_validator import (  # noqa: E402
    LapView,
    classify_row,
    leakage_mismatches,
    render_report,
    validate,
)


def _lv(**kwargs) -> LapView:
    base = dict(
        lap_id=1,
        session_uid=1,
        vehicle_idx=21,
        lap_number=5,
        track="Test",
        lap_time_ms=80000,
        is_outlap=False,
        is_inlap=False,
        is_valid=True,
        compound_at_start=17,
        tyre_age_at_start=4,
        fuel_at_start_kg=70.0,
        session_time_start=100.0,
        session_time_end=180.0,
        delta_previous_lap_ms=-200,
        rolling_mean_3_lap_ms=81000.0,
        rolling_median_3_lap_ms=80000.0,
        rolling_mean_5_lap_ms=82000.0,
        pace_delta_from_stint_baseline_ms=100.0,
        stint_id=1,
        lap_in_stint=5,
        tyre_wear_avg_start=10.0,
        tyre_wear_avg_end=12.0,
        tyre_wear_delta_avg=2.0,
        fuel_at_end_kg=68.7,
        fuel_consumed_kg=1.3,
        ers_deployed_total_j=1e6,
        ers_harvested_total_j=2e6,
        avg_g_force_lat=0.1,
        max_g_force_lat=4.0,
        avg_g_force_long=0.0,
        min_g_force_long=-3.0,
        max_yaw_rate=1.2,
        total_damage_delta=0.0,
        any_tyre_damage_increase=False,
        start_position=5,
        end_position=5,
        positions_gained=0,
        pit_this_lap=False,
        had_safety_car=False,
        max_sector_flag=0,
        pct_full_throttle=0.4,
        pct_heavy_brake=0.1,
        pct_coasting=0.05,
        pct_drs_open=0.2,
        weather=0,
        track_temperature=30,
        air_temperature=22,
        avg_speed_kmh=200.0,
        max_speed_kmh=310.0,
    )
    base.update(kwargs)
    return LapView(**base)  # type: ignore[arg-type]


class ClassifyRuleTests(unittest.TestCase):
    def test_impossible_lap_time(self) -> None:
        codes = {f.code for f in classify_row(_lv(lap_time_ms=100), None)}
        self.assertIn("IMPOSSIBLE_LAP_TIME", codes)

    def test_pit_wear_reset_is_expected_not_error(self) -> None:
        findings = classify_row(
            _lv(tyre_wear_delta_avg=-40.0, pit_this_lap=True, is_inlap=True),
            _lv(lap_number=4, stint_id=1, lap_in_stint=4, tyre_age_at_start=10),
        )
        self.assertTrue(any(f.code == "PIT_WEAR_RESET" and f.severity == "expected" for f in findings))
        self.assertFalse(any(f.code == "UNEXPECTED_WEAR_DECREASE" for f in findings))

    def test_wear_decrease_without_pit_is_error(self) -> None:
        codes = {f.code for f in classify_row(_lv(tyre_wear_delta_avg=-5.0, pit_this_lap=False), None)}
        self.assertIn("UNEXPECTED_WEAR_DECREASE", codes)

    def test_pct_out_of_range(self) -> None:
        codes = {f.code for f in classify_row(_lv(pct_full_throttle=1.5), None)}
        self.assertIn("PCT_OUT_OF_RANGE", codes)

    def test_rolling_before_lap_3_is_error(self) -> None:
        codes = {
            f.code
            for f in classify_row(
                _lv(lap_number=2, rolling_mean_3_lap_ms=80000.0, rolling_mean_5_lap_ms=None),
                None,
            )
        }
        self.assertIn("ROLLING3_USES_FUTURE_OR_MISSING", codes)

    def test_negative_fuel_consumed(self) -> None:
        codes = {f.code for f in classify_row(_lv(fuel_consumed_kg=-0.2), None)}
        self.assertIn("NEGATIVE_FUEL_CONSUMED", codes)

    def test_age_drop_without_stint_is_error(self) -> None:
        prev = _lv(lap_number=10, stint_id=1, lap_in_stint=10, tyre_age_at_start=12)
        cur = _lv(lap_number=11, stint_id=1, lap_in_stint=11, tyre_age_at_start=0)
        codes = {f.code for f in classify_row(cur, prev)}
        self.assertIn("AGE_DROP_WITHOUT_STINT", codes)


class LeakageRecomputeTests(unittest.TestCase):
    def test_stored_rolling_matching_past_only_has_zero_mismatches(self) -> None:
        times = [90000, 88000, 86000, 85000, 84000]
        rows = []
        for i, t in enumerate(times, start=1):
            rows.append(
                _lv(
                    lap_id=i,
                    lap_number=i,
                    lap_time_ms=t,
                    stint_id=1,
                    lap_in_stint=i,
                    tyre_age_at_start=i - 1,
                    is_outlap=(i == 1),
                    rolling_mean_3_lap_ms=None,
                    rolling_median_3_lap_ms=None,
                    rolling_mean_5_lap_ms=None,
                    delta_previous_lap_ms=None,
                    pace_delta_from_stint_baseline_ms=None,
                )
            )
        from telemetry.feature_builder import PaceLap, assign_pace

        pace = [
            PaceLap(
                lap_number=r.lap_number,
                lap_time_ms=r.lap_time_ms,
                is_outlap=r.is_outlap,
                is_inlap=r.is_inlap,
                tyre_age_at_start=r.tyre_age_at_start,
                pit_stops_end=None,
                stint_id=r.stint_id or 1,
                lap_in_stint=r.lap_in_stint or 1,
            )
            for r in rows
        ]
        assign_pace(pace)
        for r, p in zip(rows, pace):
            r.delta_previous_lap_ms = p.delta_previous_lap_ms
            r.rolling_mean_3_lap_ms = p.rolling_mean_3_lap_ms
            r.rolling_median_3_lap_ms = p.rolling_median_3_lap_ms
            r.rolling_mean_5_lap_ms = p.rolling_mean_5_lap_ms
            r.pace_delta_from_stint_baseline_ms = p.pace_delta_from_stint_baseline_ms
        counts = leakage_mismatches(rows)
        self.assertEqual(counts["delta_previous"], 0)
        self.assertEqual(counts["rolling_mean_3"], 0)
        self.assertEqual(counts["rolling_mean_5"], 0)
        self.assertEqual(counts["stint_baseline"], 0)
        self.assertIsNone(rows[1].rolling_mean_3_lap_ms)
        self.assertIsNotNone(rows[2].rolling_mean_3_lap_ms)

    def test_future_contaminated_rolling_is_detected(self) -> None:
        rows = [
            _lv(lap_id=1, lap_number=1, lap_time_ms=90000, rolling_mean_3_lap_ms=None, rolling_mean_5_lap_ms=None, delta_previous_lap_ms=None, pace_delta_from_stint_baseline_ms=None, stint_id=1, lap_in_stint=1),
            _lv(lap_id=2, lap_number=2, lap_time_ms=88000, rolling_mean_3_lap_ms=None, rolling_mean_5_lap_ms=None, delta_previous_lap_ms=-2000, pace_delta_from_stint_baseline_ms=None, stint_id=1, lap_in_stint=2),
            _lv(lap_id=3, lap_number=3, lap_time_ms=86000, rolling_mean_3_lap_ms=999999.0, rolling_mean_5_lap_ms=None, delta_previous_lap_ms=-2000, pace_delta_from_stint_baseline_ms=None, stint_id=1, lap_in_stint=3),
        ]
        counts = leakage_mismatches(rows)
        self.assertGreater(counts["rolling_mean_3"], 0)


class CorpusSizeTests(unittest.TestCase):
    """Counts follow the corpus that was loaded; nothing assumes a fixed number of laps."""

    def _corpus(self, laps_per_session: dict[int, int]) -> list[LapView]:
        rows = []
        lap_id = 1
        for uid, n in laps_per_session.items():
            for lap in range(1, n + 1):
                rows.append(_lv(lap_id=lap_id, session_uid=uid, lap_number=lap, lap_in_stint=lap))
                lap_id += 1
        return rows

    def test_sessions_and_rows_follow_input(self) -> None:
        for shape in ({1: 3}, {1: 3, 2: 2}, {1: 4, 2: 1, 3: 2}):
            result = validate(self._corpus(shape))
            self.assertEqual(len(result.rows), sum(shape.values()))
            self.assertEqual(len(result.sessions), len(shape))
            self.assertEqual(sorted(s.n for s in result.sessions), sorted(shape.values()))

    def test_report_states_loaded_counts(self) -> None:
        report = render_report(validate(self._corpus({1: 4, 2: 1, 3: 2})))
        self.assertIn("(3 sessions, 7 laps)", report)
        self.assertNotIn("7 sessions", report)


def _corpus_counts() -> tuple[int, int, int, int]:
    """(laps, feature rows, laps without a feature row, sessions with features) in the live DB."""
    from telemetry.lap_builder import connect

    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT (SELECT COUNT(*) FROM lap), "
                "(SELECT COUNT(*) FROM lap_feature), "
                "(SELECT COUNT(*) FROM lap l LEFT JOIN lap_feature lf ON lf.lap_id = l.lap_id "
                " WHERE lf.lap_id IS NULL), "
                "(SELECT COUNT(DISTINCT l.session_uid) FROM lap l JOIN lap_feature lf ON lf.lap_id = l.lap_id)"
            )
            return tuple(int(v) for v in cur.fetchone())  # type: ignore[return-value]
    finally:
        conn.close()


class IntegrationDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._skip_reason = None
        cls.counts = None
        try:
            from telemetry.feature_validator import run_validation

            before = _corpus_counts()
            cls.result = run_validation()
            after = _corpus_counts()
        except Exception as exc:  # pragma: no cover
            cls._skip_reason = f"database not reachable: {exc}"
            cls.result = None
            return
        if before != after:  # pragma: no cover
            cls._skip_reason = f"corpus changed while validating ({before} -> {after}); a recording is running"
        cls.counts = after

    def setUp(self) -> None:
        if self._skip_reason:
            self.skipTest(self._skip_reason)

    def test_no_validation_errors_on_corpus(self) -> None:
        errors = [f for f in self.result.findings if f.severity == "error"]
        self.assertEqual(errors, [])

    def test_pace_columns_match_causal_recompute(self) -> None:
        leak = self.result.leakage_total
        self.assertEqual(leak["delta_previous"], 0)
        self.assertEqual(leak["rolling_mean_3"], 0)
        self.assertEqual(leak["rolling_median_3"], 0)
        self.assertEqual(leak["rolling_mean_5"], 0)
        self.assertEqual(leak["stint_baseline"], 0)

    def test_feature_row_count_matches_lap(self) -> None:
        """Every lap has exactly one feature row, and the validator loads all of them."""
        n_lap, n_feature, n_missing, n_sessions = self.counts
        self.assertEqual(n_missing, 0)
        self.assertEqual(n_feature, n_lap)
        self.assertEqual(len(self.result.rows), n_lap)
        self.assertEqual(len(self.result.sessions), n_sessions)


if __name__ == "__main__":
    unittest.main()
