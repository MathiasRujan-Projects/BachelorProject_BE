"""Unit tests for PHASE 2 lap feature helpers. Integration hits Timescale when reachable."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.feature_builder import (  # noqa: E402
    PaceLap,
    assign_pace,
    assign_stints,
    counter_delta,
    fuel_consumed_kg,
    is_new_stint,
    max_abs_yaw_rate,
    pick_first,
    pick_last,
    previous_lap_delta,
    rolling_mean,
    rolling_median,
    wear_delta,
    wrapped_yaw_delta,
    yaw_rate,
)


def _lap(
    n: int,
    *,
    time: int | None = 80000,
    out: bool = False,
    inn: bool = False,
    age: int | None = 1,
    pits: int | None = 0,
) -> PaceLap:
    return PaceLap(
        lap_number=n,
        lap_time_ms=time,
        is_outlap=out,
        is_inlap=inn,
        tyre_age_at_start=age,
        pit_stops_end=pits,
    )


class DuplicateSessionTimeTests(unittest.TestCase):
    def test_tie_break_uses_id_not_insertion_order(self) -> None:
        rows = [(0.0, 20, 77.3), (0.0, 5, 77.4), (0.1, 21, 77.2)]
        self.assertEqual(pick_first(rows), 77.4)
        self.assertEqual(pick_last(rows), 77.2)

    def test_empty_is_none(self) -> None:
        self.assertIsNone(pick_first([]))
        self.assertIsNone(pick_last([]))


class DeltaPreviousTests(unittest.TestCase):
    def test_subtracts_previous_only(self) -> None:
        times: list[int | None] = [90000, 88000, 87000]
        self.assertIsNone(previous_lap_delta(times, 0))
        self.assertEqual(previous_lap_delta(times, 1), -2000)
        self.assertEqual(previous_lap_delta(times, 2), -1000)

    def test_null_if_either_missing(self) -> None:
        times: list[int | None] = [90000, None, 87000]
        self.assertIsNone(previous_lap_delta(times, 1))
        self.assertIsNone(previous_lap_delta(times, 2))


class RollingNoFutureLeakageTests(unittest.TestCase):
    def test_window_is_l_and_previous_only(self) -> None:
        times: list[int | None] = [100, 90, 80, 99999]
        self.assertEqual(rolling_mean(times, 2, 3), 90.0)
        self.assertEqual(rolling_median(times, 2, 3), 90.0)
        self.assertIsNone(rolling_mean(times, 1, 3))
        self.assertEqual(rolling_mean(times, 4 - 1, 3), (90 + 80 + 99999) / 3)

    def test_future_change_does_not_affect_current(self) -> None:
        times: list[int | None] = [100000, 90000, 80000, 70000]
        before = rolling_mean(times, 2, 3)
        times[3] = 1
        after = rolling_mean(times, 2, 3)
        self.assertEqual(before, after)
        self.assertEqual(before, (100000 + 90000 + 80000) / 3)

    def test_mean_5_requires_five_times(self) -> None:
        times: list[int | None] = [1, 2, 3, 4, None]
        self.assertIsNone(rolling_mean(times, 4, 5))
        times[4] = 5
        self.assertEqual(rolling_mean(times, 4, 5), 3.0)


class WearFuelNullTests(unittest.TestCase):
    def test_wear_delta(self) -> None:
        self.assertEqual(wear_delta(10.0, 12.5), 2.5)
        self.assertIsNone(wear_delta(None, 12.5))
        self.assertIsNone(wear_delta(10.0, None))

    def test_fuel_consumed_and_refuel_is_null(self) -> None:
        self.assertAlmostEqual(fuel_consumed_kg(70.0, 68.4), 1.6)
        self.assertIsNone(fuel_consumed_kg(70.0, 70.2))
        self.assertIsNone(fuel_consumed_kg(None, 68.0))
        self.assertEqual(fuel_consumed_kg(70.0, 70.0), 0.0)

    def test_counter_delta_rejects_decrease(self) -> None:
        self.assertEqual(counter_delta(10.0, 40.0, False), 30.0)
        self.assertIsNone(counter_delta(10.0, 40.0, True))
        self.assertIsNone(counter_delta(40.0, 10.0, False))
        self.assertIsNone(counter_delta(None, 10.0, False))


class StintDetectionTests(unittest.TestCase):
    def test_lap_one_opens_stint(self) -> None:
        self.assertTrue(
            is_new_stint(
                lap_number=1,
                tyre_age=0,
                prev_tyre_age=None,
                pit_stops=0,
                prev_pit_stops=None,
                has_previous=False,
            )
        )

    def test_age_drop_opens_stint(self) -> None:
        self.assertTrue(
            is_new_stint(
                lap_number=12,
                tyre_age=0,
                prev_tyre_age=18,
                pit_stops=1,
                prev_pit_stops=1,
                has_previous=True,
            )
        )

    def test_pit_count_alone_does_not_open_stint(self) -> None:
        self.assertFalse(
            is_new_stint(
                lap_number=20,
                tyre_age=5,
                prev_tyre_age=4,
                pit_stops=2,
                prev_pit_stops=1,
                has_previous=True,
            )
        )

    def test_compound_change_opens_stint(self) -> None:
        self.assertTrue(
            is_new_stint(
                lap_number=20,
                tyre_age=0,
                prev_tyre_age=4,
                pit_stops=2,
                prev_pit_stops=1,
                compound=19,
                prev_compound=18,
                has_previous=True,
            )
        )

    def test_outlap_flag_alone_does_not_open_stint(self) -> None:
        laps = [
            _lap(10, age=5, pits=1, out=False),
            _lap(11, age=6, pits=1, out=True),
        ]
        assign_stints(laps)
        self.assertEqual(laps[0].stint_id, 1)
        self.assertEqual(laps[1].stint_id, 1)
        self.assertEqual(laps[1].lap_in_stint, 2)

    def test_lap_in_stint_resets_after_new_stint(self) -> None:
        laps = [
            _lap(1, age=0, pits=0),
            _lap(2, age=1, pits=0),
            _lap(3, age=0, pits=1),
            _lap(4, age=1, pits=1),
        ]
        assign_stints(laps)
        self.assertEqual([r.stint_id for r in laps], [1, 1, 2, 2])
        self.assertEqual([r.lap_in_stint for r in laps], [1, 2, 1, 2])


class BaselineNoFutureTests(unittest.TestCase):
    def test_baseline_excludes_l_outlap_inlap_and_future(self) -> None:
        laps = [
            _lap(1, time=100000, out=True, age=0, pits=0),
            _lap(2, time=90000, age=1, pits=0),
            _lap(3, time=88000, inn=True, age=2, pits=0),
            _lap(4, time=87000, age=3, pits=0),
        ]
        assign_stints(laps)
        assign_pace(laps)
        self.assertIsNone(laps[0].pace_delta_from_stint_baseline_ms)
        self.assertIsNone(laps[1].pace_delta_from_stint_baseline_ms)
        self.assertEqual(laps[2].pace_delta_from_stint_baseline_ms, 88000 - 90000)
        self.assertEqual(laps[3].pace_delta_from_stint_baseline_ms, 87000 - 90000)
        self.assertEqual(laps[2].delta_previous_lap_ms, -2000)

    def test_changing_next_lap_time_does_not_change_current_baseline(self) -> None:
        laps = [
            _lap(1, time=90000, age=0),
            _lap(2, time=88000, age=1),
            _lap(3, time=1, age=2),
        ]
        assign_stints(laps)
        assign_pace(laps)
        delta_lap2 = laps[1].pace_delta_from_stint_baseline_ms
        laps[2].lap_time_ms = 999999
        assign_pace(laps)
        self.assertEqual(laps[1].pace_delta_from_stint_baseline_ms, delta_lap2)
        self.assertEqual(laps[1].rolling_mean_3_lap_ms, None)


class YawWrapTests(unittest.TestCase):
    def test_wrap_prefers_short_way_across_pi(self) -> None:
        dy = wrapped_yaw_delta(-3.1, 3.1)
        self.assertLess(abs(dy), 0.2)
        self.assertGreater(dy, 0)

    def test_dt_non_positive_is_none(self) -> None:
        self.assertIsNone(yaw_rate(0.2, 0.1, 1.0, 1.0))
        self.assertIsNone(yaw_rate(0.2, 0.1, 1.0, 1.5))

    def test_duplicate_time_skipped_for_rate(self) -> None:
        samples = [
            (1.0, 1, 0.0),
            (1.0, 2, 0.01),
            (1.05, 3, 0.02),
        ]
        peak = max_abs_yaw_rate(samples)
        self.assertIsNotNone(peak)
        self.assertAlmostEqual(peak, 0.2, places=5)


class IntegrationDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._skip_reason = None
        try:
            from telemetry.feature_builder import connect, list_session_uids

            conn = connect()
            try:
                uids = list_session_uids(conn)
            finally:
                conn.close()
            if not uids:
                cls._skip_reason = "no lap rows in database"
            else:
                cls.session_uid = uids[0]
        except Exception as exc:  # pragma: no cover - env dependent
            cls._skip_reason = f"database not reachable: {exc}"

    def setUp(self) -> None:
        if self._skip_reason:
            self.skipTest(self._skip_reason)

    def test_second_run_does_not_duplicate_features(self) -> None:
        from telemetry.feature_builder import connect, process_session

        uid = self.session_uid
        conn = connect()
        try:
            with conn.transaction():
                first = process_session(conn, uid)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM lap_feature lf JOIN lap l ON l.lap_id = lf.lap_id WHERE l.session_uid = %s",
                    (uid,),
                )
                count_after_first = int(cur.fetchone()[0])
            with conn.transaction():
                second = process_session(conn, uid)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM lap_feature lf JOIN lap l ON l.lap_id = lf.lap_id WHERE l.session_uid = %s",
                    (uid,),
                )
                count_after_second = int(cur.fetchone()[0])
                cur.execute(
                    """
                    SELECT lf.lap_id, COUNT(*)
                    FROM lap_feature lf
                    JOIN lap l ON l.lap_id = lf.lap_id
                    WHERE l.session_uid = %s
                    GROUP BY lf.lap_id
                    HAVING COUNT(*) > 1
                    """,
                    (uid,),
                )
                dupes = cur.fetchall()
                cur.execute(
                    """
                    SELECT COUNT(*) FROM lap_feature lf
                    JOIN lap l ON l.lap_id = lf.lap_id
                    WHERE l.session_uid = %s
                      AND lf.rolling_mean_3_lap_ms IS NOT NULL
                      AND l.lap_number < 3
                    """,
                    (uid,),
                )
                leak_early = int(cur.fetchone()[0])
        finally:
            conn.close()

        self.assertGreater(first["written"], 0)
        self.assertEqual(second["inserted"], 0)
        self.assertEqual(second["updated"], first["written"])
        self.assertEqual(count_after_first, count_after_second)
        self.assertEqual(dupes, [])
        self.assertEqual(count_after_second, first["written"])
        self.assertEqual(leak_early, 0)


if __name__ == "__main__":
    unittest.main()
