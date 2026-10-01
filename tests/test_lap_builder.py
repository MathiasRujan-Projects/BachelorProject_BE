"""Unit tests for lap_builder heuristics. Integration tests hit Timescale when reachable."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.lap_builder import (  # noqa: E402
    LapWindow,
    completed_lap_time_ms,
    derive_lap_records,
)


def _w(
    *,
    vehicle_idx: int = 21,
    lap_number: int = 2,
    t_start: float = 100.0,
    t_end: float = 180.0,
    pit_start: int = 0,
    pit_end: int = 0,
    in_pit: bool = False,
    next_last_lap_time: int | None = 90000,
    compound: int | None = 17,
    tyre_age: int | None = 1,
    fuel_kg: float | None = 70.0,
    flagged_invalid: bool | None = False,
    sector1_ms: int | None = None,
    sector2_ms: int | None = None,
) -> LapWindow:
    return LapWindow(
        flagged_invalid=flagged_invalid,
        sector1_ms=sector1_ms,
        sector2_ms=sector2_ms,
        vehicle_idx=vehicle_idx,
        lap_number=lap_number,
        t_start=t_start,
        t_end=t_end,
        pit_start=pit_start,
        pit_end=pit_end,
        in_pit=in_pit,
        next_last_lap_time=next_last_lap_time,
        compound=compound,
        tyre_age=tyre_age,
        fuel_kg=fuel_kg,
    )


class CompletedLapTimeTests(unittest.TestCase):
    def test_uses_next_lap_last_lap_time_when_above_500(self) -> None:
        self.assertEqual(completed_lap_time_ms(84100), 84100)

    def test_rejects_500_and_below(self) -> None:
        self.assertIsNone(completed_lap_time_ms(500))
        self.assertIsNone(completed_lap_time_ms(0))
        self.assertIsNone(completed_lap_time_ms(None))

    def test_rejects_non_integer(self) -> None:
        self.assertIsNone(completed_lap_time_ms("x"))  # type: ignore[arg-type]


class DeriveRecordTests(unittest.TestCase):
    def test_lap_time_comes_from_l_plus_one_not_current(self) -> None:
        rows = derive_lap_records(
            [
                _w(lap_number=4, next_last_lap_time=91000),
                _w(lap_number=5, next_last_lap_time=92000),
            ]
        )
        by_lap = {r.lap_number: r for r in rows}
        self.assertEqual(by_lap[4].lap_time_ms, 91000)
        self.assertTrue(by_lap[4].is_valid)
        self.assertEqual(by_lap[5].lap_time_ms, 92000)

    def test_missing_next_time_is_null_and_not_valid(self) -> None:
        rec = derive_lap_records([_w(lap_number=70, next_last_lap_time=None)])[0]
        self.assertIsNone(rec.lap_time_ms)
        self.assertFalse(rec.is_valid)

    def test_sectors_without_source_are_null(self) -> None:
        rec = derive_lap_records([_w()])[0]
        self.assertIsNone(rec.sector1_ms)
        self.assertIsNone(rec.sector2_ms)
        self.assertIsNone(rec.sector3_ms)

    def test_sector3_is_lap_minus_s1_s2(self) -> None:
        rec = derive_lap_records([_w(next_last_lap_time=90000, sector1_ms=28000, sector2_ms=33000)])[0]
        self.assertEqual((rec.sector1_ms, rec.sector2_ms, rec.sector3_ms), (28000, 33000, 29000))

    def test_inconsistent_sectors_are_dropped(self) -> None:
        rec = derive_lap_records([_w(next_last_lap_time=60000, sector1_ms=30000, sector2_ms=31000)])[0]
        self.assertIsNone(rec.sector3_ms)
        self.assertIsNone(rec.sector1_ms)

    def test_invalid_flag_marks_timed_lap_invalid(self) -> None:
        rec = derive_lap_records([_w(flagged_invalid=True)])[0]
        self.assertEqual(rec.lap_time_ms, 90000)
        self.assertFalse(rec.is_valid)

    def test_unknown_invalid_flag_keeps_old_behaviour(self) -> None:
        rec = derive_lap_records([_w(flagged_invalid=None)])[0]
        self.assertTrue(rec.is_valid)

    def test_outlap_only_when_pit_count_increases(self) -> None:
        rows = derive_lap_records(
            [
                _w(lap_number=10, pit_start=0, pit_end=0, tyre_age=12),
                _w(lap_number=11, pit_start=1, pit_end=1, tyre_age=0, next_last_lap_time=105000),
            ]
        )
        by_lap = {r.lap_number: r for r in rows}
        self.assertFalse(by_lap[10].is_outlap)
        self.assertTrue(by_lap[11].is_outlap)

    def test_outlap_when_tyre_age_drops(self) -> None:
        rows = derive_lap_records(
            [
                _w(lap_number=20, tyre_age=18, pit_start=1, pit_end=1),
                _w(lap_number=21, tyre_age=0, pit_start=1, pit_end=1),
            ]
        )
        self.assertTrue({r.lap_number: r for r in rows}[21].is_outlap)

    def test_first_lap_is_not_assumed_outlap(self) -> None:
        rec = derive_lap_records([_w(lap_number=1, tyre_age=0)])[0]
        self.assertFalse(rec.is_outlap)

    def test_inlap_when_in_pit_or_next_pit_increases(self) -> None:
        rows = derive_lap_records(
            [
                _w(lap_number=8, in_pit=True, pit_start=0, pit_end=0),
                _w(lap_number=9, in_pit=False, pit_start=1, pit_end=1),
            ]
        )
        by_lap = {r.lap_number: r for r in rows}
        self.assertTrue(by_lap[8].is_inlap)
        self.assertTrue(by_lap[9].is_outlap)

    def test_compound_and_fuel_pass_through_or_null(self) -> None:
        rec = derive_lap_records([_w(compound=None, fuel_kg=None, tyre_age=None)])[0]
        self.assertIsNone(rec.compound_at_start)
        self.assertIsNone(rec.fuel_at_start_kg)
        self.assertIsNone(rec.tyre_age_at_start)


class IntegrationDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._skip_reason = None
        try:
            from telemetry.lap_builder import connect, list_session_uids
            conn = connect()
            try:
                uids = list_session_uids(conn)
            finally:
                conn.close()
            if not uids:
                cls._skip_reason = "no race_state sessions in database"
            else:
                cls.session_uid = uids[0]
        except Exception as exc:  # pragma: no cover - env dependent
            cls._skip_reason = f"database not reachable: {exc}"

    def setUp(self) -> None:
        if self._skip_reason:
            self.skipTest(self._skip_reason)

    def test_second_run_does_not_duplicate_laps(self) -> None:
        from telemetry.lap_builder import connect, process_session

        uid = self.session_uid
        conn = connect()
        try:
            with conn.transaction():
                first = process_session(conn, uid)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM lap WHERE session_uid = %s",
                    (uid,),
                )
                count_after_first = int(cur.fetchone()[0])

            with conn.transaction():
                second = process_session(conn, uid)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM lap WHERE session_uid = %s",
                    (uid,),
                )
                count_after_second = int(cur.fetchone()[0])
                cur.execute(
                    """
                    SELECT session_uid, vehicle_idx, lap_number, COUNT(*)
                    FROM lap
                    WHERE session_uid = %s
                    GROUP BY 1, 2, 3
                    HAVING COUNT(*) > 1
                    """,
                    (uid,),
                )
                dupes = cur.fetchall()
        finally:
            conn.close()

        self.assertGreater(first["written"], 0)
        self.assertEqual(second["inserted"], 0)
        self.assertEqual(second["updated"], first["written"])
        self.assertEqual(count_after_first, count_after_second)
        self.assertEqual(dupes, [])
        self.assertEqual(count_after_second, first["written"])


if __name__ == "__main__":
    unittest.main()
