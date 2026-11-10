"""Opponent dataset: F1 26 parsing, per-lap tracking, separation from the player dataset."""
from __future__ import annotations

import re
import struct
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry import opponent_validation as ov  # noqa: E402
from telemetry.opponent_telemetry import (  # noqa: E402
    OPPONENT_TABLES,
    REWIND_CLEAR_SQL,
    REWIND_DELETE_SQL,
    OpponentTracker,
    merge_pending,
    rewind_pending,
    upsert_sql,
)
from telemetry.parser import parse_f1_packet  # noqa: E402
from telemetry.pg_sink import TelemetryPgSink, parsed_to_pg_rows, to_pg_session_uid  # noqa: E402
from telemetry.state import TelemetryState  # noqa: E402

UID = 9_200_000_001
P = ov.PLAYER_IDX


def _history(car: int = 1, **kw) -> bytes:
    laps = kw.get("laps", [(91_234, 65_001, 14_000, 12_233, 0x0F), (90_500, 27_000, 33_000, 30_500, 0x01), (0, 28_000, 0, 0, 0)])
    stints = kw.get("stints", [(2, 18, 18), (255, 17, 17)])
    return ov.session_history_packet(UID, 100.0, 50, P, car, laps, stints, 50)


def _laps(cars, t=10.0, frame=10):
    return ov.lap_data_packet(UID, t, frame, P, cars, frame)


def _status(tyres, t=10.0, frame=10):
    return ov.car_status_packet(UID, t, frame, P, tyres, frame)


def _observe(tracker: OpponentTracker, packet: bytes):
    return tracker.observe(parse_f1_packet(packet), to_pg_session_uid(UID))


def _race_rows(plan: ov.RacePlan):
    tracker, pending = OpponentTracker(), {}
    uid = to_pg_session_uid(UID)
    for packet in ov.race_packets(UID, plan):
        parsed = parse_f1_packet(packet)
        if parsed.get("events", {}).get("event_type") == "FLBK":
            tracker.reset_session(uid, parsed["events"]["event_details"]["flashback_session_time"])
        for table, row in tracker.observe(parsed, uid):
            merge_pending(pending, table, row)
        rewound = tracker.take_rewound()
        if rewound:
            rewind_pending(pending, uid, rewound)
    return pending


class ParserTests(unittest.TestCase):
    def test_session_history_laps_and_stints(self) -> None:
        sh = parse_f1_packet(_history())["session_history"]
        self.assertEqual(sh["car_idx"], 1)
        self.assertEqual([lap["lap_number"] for lap in sh["laps"]], [1, 2])  # partial lap 3 left out
        first = sh["laps"][0]
        self.assertEqual((first["lap_time_ms"], first["sector1_ms"], first["sector2_ms"], first["sector3_ms"]),
                         (91_234, 65_001, 14_000, 12_233))
        self.assertEqual(first["lap_valid_flags"], 0x0F)
        self.assertEqual(sh["stints"], [
            {"stint_idx": 0, "end_lap": 2, "compound_actual": 18, "compound_visual": 18},
            {"stint_idx": 1, "end_lap": None, "compound_actual": 17, "compound_visual": 17},
        ])

    def test_session_history_size_and_format_checked(self) -> None:
        packet = _history()
        self.assertEqual(len(packet), 1460)
        self.assertIsNone(parse_f1_packet(packet[:-1]))
        self.assertIsNone(parse_f1_packet(struct.pack("<H", 2025) + packet[2:]))

    def test_final_classification(self) -> None:
        cars = {
            0: {"position": 2, "num_laps": 6, "grid": 3, "pit_stops": 1, "result_status": 3, "best_lap_ms": 90_100,
                "total_time_s": 545.25, "stints": [(3, 18, 18), (6, 17, 17)]},
            5: {"position": 1, "num_laps": 6, "grid": 1, "pit_stops": 0, "result_status": 3, "best_lap_ms": 89_900,
                "total_time_s": 540.5, "stints": [(6, 19, 19)]},
        }
        packet = ov.final_classification_packet(UID, 600.0, 900, P, cars, 900)
        self.assertEqual(len(packet), 1134)
        fc = parse_f1_packet(packet)["final_classification"]
        self.assertEqual(fc["num_cars"], 2)
        by = {c["vehicle_idx"]: c for c in fc["cars"]}
        self.assertEqual(set(by), {0, 5})
        self.assertEqual((by[0]["position"], by[0]["num_pit_stops"], by[0]["best_lap_time_ms"]), (2, 1, 90_100))
        self.assertAlmostEqual(by[0]["total_race_time_s"], 545.25)
        self.assertEqual([(s["end_lap"], s["compound_actual"]) for s in by[0]["stints"]], [(3, 18), (6, 17)])

    def test_all_car_fields(self) -> None:
        cars = {P: ov.CarFrame(5, 90_000, 4), 7: ov.CarFrame(6, 91_500, 2, pit_status=1, pit_stops=2)}
        row = {c["index"]: c for c in parse_f1_packet(_laps(cars))["cars_progress"]}[7]
        self.assertEqual((row["last_lap_time_ms"], row["num_pit_stops"], row["pit_status"], row["current_lap_num"]),
                         (91_500, 2, 1, 6))
        status = {c["index"]: c for c in parse_f1_packet(_status({P: (18, 18, 4), 7: (17, 17, 11)}))["cars_compounds"]}
        self.assertEqual((status[7]["tyre_compound_actual"], status[7]["tyres_age_laps"]), (17, 11))

    def test_participant_telemetry_setting(self) -> None:
        packet = ov.participants_packet(UID, 1.0, 1, P, {0: (1, "AI", 1), 1: (0, "Human", 0), 2: (0, "Me", 1)}, 1)
        rows = {p["vehicle_idx"]: p for p in parse_f1_packet(packet)["participants"]}
        self.assertEqual((rows[1]["name"], rows[1]["your_telemetry"], rows[1]["ai_controlled"]), ("Human", 0, 0))


class PlayerDatasetUnchangedTests(unittest.TestCase):
    def test_opponent_packets_give_no_player_rows(self) -> None:
        cars = {0: {"position": 1, "num_laps": 6, "grid": 1, "pit_stops": 0, "result_status": 3,
                    "best_lap_ms": 90_000, "total_time_s": 540.0, "stints": [(6, 18, 18)]}}
        for packet in (_history(), ov.final_classification_packet(UID, 1.0, 1, P, cars, 1)):
            rows, meta = parsed_to_pg_rows(parse_f1_packet(packet))
            self.assertEqual(rows, [])
            self.assertEqual(meta["primary_vehicle_idx"], P)

    def test_player_rows_hold_only_the_player(self) -> None:
        cars = {P: ov.CarFrame(5, 90_000, 4), 0: ov.CarFrame(6, 89_000, 1), 1: ov.CarFrame(6, 89_500, 2)}
        for packet in (_laps(cars), _status({P: (18, 18, 4), 0: (17, 17, 9), 1: (16, 16, 2)})):
            rows, _ = parsed_to_pg_rows(parse_f1_packet(packet))
            self.assertTrue(rows)
            self.assertEqual({r["vehicle_idx"] for _, r in rows}, {P})

    def test_history_is_not_live_state(self) -> None:
        state = TelemetryState()
        state.update(parse_f1_packet(_history()))
        self.assertNotIn("session_history", state.get_latest())

    def test_player_pipeline_never_reads_opponent_tables(self) -> None:
        # sc_pit_loss and overtake_model are offline analyses (they call load_opponent_laps explicitly).
        allowed = {"opponent_telemetry.py", "opponent_validation.py", "pg_sink.py", "sc_pit_loss.py", "overtake_model.py"}
        pattern = re.compile(r"opponent_(lap|stint|result|participant|telemetry)|all_car_lap")
        offenders = [
            p.name for p in (BACKEND / "telemetry").glob("*.py")
            if p.name not in allowed and pattern.search(p.read_text(encoding="utf-8"))
        ]
        self.assertEqual(offenders, [])


class TrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = _race_rows(ov.RacePlan())
        self.laps = {k[1][1:]: v for k, v in self.rows.items() if k[0] == "opponent_lap"}

    def test_every_opponent_lap_once_never_the_player(self) -> None:
        self.assertFalse([k for k, r in self.rows.items() if r["vehicle_idx"] == P])
        for idx, n in ((0, 6), (1, 6), (3, 4)):
            self.assertEqual(sorted(lap for (car, lap) in self.laps if car == idx), list(range(1, n + 1)))
        for (idx, lap), r in self.laps.items():
            self.assertEqual(r["lap_time_ms"], ov.lap_ms(idx, lap))
            self.assertIn(r.get("last_lap_time_ms"), (ov.lap_ms(idx, lap), None))

    def test_final_lap_without_lap_increment(self) -> None:
        self.assertEqual(self.laps[(0, 6)]["last_lap_time_ms"], ov.lap_ms(0, 6))
        self.assertEqual(self.laps[(0, 6)]["result_status_end"], 3)

    def test_pit_lap_and_tyres(self) -> None:
        pit = self.laps[(1, 3)]
        self.assertEqual((pit["pitted"], pit["compound_actual_start"], pit["compound_actual_end"]), (1, 18, 17))
        after = self.laps[(1, 4)]
        self.assertEqual((after["pitted"], after["compound_actual_start"], after["tyre_age_start"]), (0, 17, 0))
        # The start tyre is sampled after the line, where the game counts the age up.
        for lap in range(2, 6):
            r = self.laps[(0, lap)]
            self.assertEqual(r["tyre_age_start"], r["tyre_age_end"])
            self.assertEqual(r["pitted"], 0)

    def test_stints_and_result(self) -> None:
        hist = sorted(r["stint_idx"] for k, r in self.rows.items() if k[0] == "opponent_stint" and r["vehicle_idx"] == 1 and r["source"] == "history")
        self.assertEqual(hist, [0, 1])
        results = sorted(r["vehicle_idx"] for k, r in self.rows.items() if k[0] == "opponent_result")
        self.assertEqual(results, [0, 1, 3])
        roster = sorted(r["vehicle_idx"] for k, r in self.rows.items() if k[0] == "opponent_participant")
        self.assertEqual(roster, [0, 1, 3])

    def test_flashback_keeps_the_same_laps(self) -> None:
        fb = _race_rows(ov.RacePlan(flashback=(3.4 * 90.5, 2.6 * 90.5)))
        rewound = {k[1][1:]: v for k, v in fb.items() if k[0] == "opponent_lap"}
        self.assertEqual(set(rewound), set(self.laps))
        # The lap in progress at the rewind point: its start is not seen again, the merge keeps the stored one.
        self.assertEqual((rewound[(1, 3)]["compound_actual_start"], rewound[(1, 3)]["pitted"]), (18, 1))
        self.assertEqual(rewound[(0, 5)], {**self.laps[(0, 5)], "session_time_end": rewound[(0, 5)]["session_time_end"]})

    def _pit_in_lap_3(self, rewind_to: float, rejoin_lap: int, pit_again: bool = False):
        """Car 0 pits at t=170 in lap 3, completes lap 3 at 190, then the race is rewound."""
        tracker, uid = OpponentTracker(), to_pg_session_uid(UID)
        _observe(tracker, _laps({0: ov.CarFrame(2, 90_000, 1)}, t=10.0, frame=10))
        _observe(tracker, _laps({0: ov.CarFrame(3, 90_500, 1)}, t=100.0, frame=20))
        _observe(tracker, _status({0: (18, 18, 4)}, t=100.5, frame=21))
        _observe(tracker, _laps({0: ov.CarFrame(3, 90_500, 1, pit_status=1)}, t=170.0, frame=30))
        _observe(tracker, _laps({0: ov.CarFrame(4, 91_000, 1)}, t=190.0, frame=40))
        tracker.reset_session(uid, rewind_to)
        _observe(tracker, _laps({0: ov.CarFrame(rejoin_lap, 90_500, 1)}, t=rewind_to, frame=50))
        rewound = tracker.take_rewound()
        if pit_again:
            _observe(tracker, _laps({0: ov.CarFrame(3, 90_500, 1, pit_status=1)}, t=175.0, frame=55))
        rows = _observe(tracker, _laps({0: ov.CarFrame(4, 91_000, 1)}, t=195.0, frame=60))
        return rewound, next(r for _, r in rows if r["lap_number"] == 3), tracker

    def test_flashback_before_the_pit_forgets_it(self) -> None:
        rewound, lap3, tracker = self._pit_in_lap_3(rewind_to=120.0, rejoin_lap=3)
        self.assertEqual(rewound, {0: 3})
        self.assertEqual(tracker.take_rewound(), {})
        self.assertEqual((lap3["pitted"], lap3["compound_actual_start"], lap3["tyre_age_start"]), (0, 18, 4))

    def test_flashback_after_the_pit_keeps_it(self) -> None:
        _, lap3, _ = self._pit_in_lap_3(rewind_to=180.0, rejoin_lap=3)
        self.assertEqual((lap3["pitted"], lap3["compound_actual_start"]), (1, 18))

    def test_pit_driven_again_after_the_flashback(self) -> None:
        _, lap3, _ = self._pit_in_lap_3(rewind_to=120.0, rejoin_lap=3, pit_again=True)
        self.assertEqual(lap3["pitted"], 1)

    def test_flashback_skips_cars_already_finished(self) -> None:
        tracker, uid = OpponentTracker(), to_pg_session_uid(UID)
        cars = {0: ov.CarFrame(6, 90_000, 1, result_status=3), 1: ov.CarFrame(5, 90_000, 2)}
        _observe(tracker, _laps(cars, t=500.0, frame=10))
        tracker.reset_session(uid)
        _observe(tracker, _laps(cars, t=490.0, frame=20))
        self.assertEqual(tracker.take_rewound(), {1: 5})

    def test_rewind_pending_drops_later_laps_and_clears_the_current_end(self) -> None:
        uid = to_pg_session_uid(UID)
        pending = {}
        for lap in (3, 4, 5):
            merge_pending(pending, "opponent_lap", {
                "session_uid": uid, "vehicle_idx": 0, "lap_number": lap, "lap_time_ms": 90_000,
                "pitted": 1, "compound_actual_start": 18, "tyre_age_start": lap,
            })
        merge_pending(pending, "opponent_lap", {"session_uid": uid, "vehicle_idx": 1, "lap_number": 5, "lap_time_ms": 91_000})
        rewind_pending(pending, uid, {0: 4})
        laps = {k[1][1:]: r for k, r in pending.items()}
        self.assertEqual(sorted(laps), [(0, 3), (0, 4), (1, 5)])
        self.assertEqual(laps[(0, 3)]["pitted"], 1)
        self.assertEqual(laps[(0, 4)], {"session_uid": uid, "vehicle_idx": 0, "lap_number": 4,
                                        "compound_actual_start": 18, "tyre_age_start": 4})

    def test_missed_laps_leave_the_start_unknown(self) -> None:
        tracker = OpponentTracker()
        _observe(tracker, _laps({0: ov.CarFrame(2, 90_000, 1)}))
        rows = _observe(tracker, _laps({0: ov.CarFrame(5, 91_000, 1)}, t=300.0, frame=40))
        self.assertEqual([(r["lap_number"], r["pitted"], r["compound_actual_start"]) for _, r in rows], [(4, None, None)])

    def test_history_written_on_change_only(self) -> None:
        tracker = OpponentTracker()
        first = _observe(tracker, _history())
        self.assertEqual(len(first), 4)
        self.assertEqual(_observe(tracker, _history()), [])
        self.assertEqual(_observe(tracker, _history(car=P)), [])

    def test_inactive_slots_and_player_ignored(self) -> None:
        tracker = OpponentTracker()
        cars = {P: ov.CarFrame(1, 0, 1), 4: ov.CarFrame(1, 0, 2, result_status=1)}
        _observe(tracker, _laps(cars))
        cars = {P: ov.CarFrame(2, 90_000, 1), 4: ov.CarFrame(2, 90_000, 2, result_status=1)}
        self.assertEqual(_observe(tracker, _laps(cars, t=95.0, frame=11)), [])


class _Cursor:
    rowcount = 0

    def __init__(self, conn) -> None:
        self.conn = conn

    def execute(self, sql, params=None) -> None:
        if self.conn.fail_on and self.conn.fail_on(sql, params):
            raise RuntimeError("bad row")
        self.conn.log.append(("execute", sql, params))

    def executemany(self, sql, rows) -> None:
        rows = list(rows)
        if self.conn.fail_on and any(self.conn.fail_on(sql, r) for r in rows):
            raise RuntimeError("bad batch")
        self.conn.log.append(("executemany", sql, rows))

    def close(self) -> None:
        pass


class _Conn:
    def __init__(self, fail_on=None, broken: bool = False) -> None:
        self.log: list = []
        self.fail_on = fail_on
        self.broken = broken
        self.closed = False
        self.commits = 0

    def cursor(self) -> _Cursor:
        return _Cursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        pass


def _sink_with(rows) -> TelemetryPgSink:
    sink = TelemetryPgSink(enabled=False, connect_kwargs={})
    sink._opp_tables = True
    for table, row in rows:
        merge_pending(sink._opp_pending, table, row)
    return sink


class SinkTests(unittest.TestCase):
    ROWS = [
        ("opponent_lap", {"session_uid": 1, "vehicle_idx": 0, "lap_number": 1, "lap_time_ms": 90_000}),
        ("opponent_lap", {"session_uid": 1, "vehicle_idx": 0, "lap_number": 1, "last_lap_time_ms": 90_000, "lap_time_ms": None}),
        ("opponent_lap", {"session_uid": 1, "vehicle_idx": 3, "lap_number": 1, "lap_time_ms": 91_000}),
        ("opponent_stint", {"session_uid": 1, "vehicle_idx": 0, "source": "history", "stint_idx": 0,
                            "end_lap": None, "compound_actual": 18, "compound_visual": 18}),
    ]

    def test_rows_merge_and_flush_in_own_transaction(self) -> None:
        sink = _sink_with(self.ROWS)
        self.assertEqual(len(sink._opp_pending), 3)
        conn = _Conn()
        self.assertTrue(sink._flush_opponents(conn))
        self.assertEqual(conn.commits, 1)
        laps = {r["vehicle_idx"]: r for r in next(rows for _, sql, rows in conn.log if "INTO opponent_lap" in sql)}
        self.assertEqual((laps[0]["lap_time_ms"], laps[0]["last_lap_time_ms"]), (90_000, 90_000))
        self.assertTrue(all("INTO opponent_" in sql for _, sql, _ in conn.log))
        self.assertEqual(sink._opp_pending, {})

    def test_bad_row_is_dropped_alone(self) -> None:
        sink = _sink_with(self.ROWS)
        conn = _Conn(fail_on=lambda sql, row: isinstance(row, dict) and row.get("vehicle_idx") == 3)
        self.assertTrue(sink._flush_opponents(conn))
        self.assertEqual((sink._opp_written, sink._opp_dropped), (2, 1))

    def test_lost_connection_keeps_rows(self) -> None:
        sink = _sink_with(self.ROWS)
        conn = _Conn(fail_on=lambda sql, row: True, broken=True)
        self.assertFalse(sink._flush_opponents(conn))
        self.assertEqual(len(sink._opp_pending), 3)

    def test_nothing_recorded_without_tables_or_when_disabled(self) -> None:
        packet = parse_f1_packet(_history())
        for tables, enabled in ((False, True), (True, False)):
            sink = TelemetryPgSink(enabled=False, connect_kwargs={}, record_opponents=enabled)
            sink._opp_tables = tables
            sink._observe_opponents(packet, to_pg_session_uid(UID))
            self.assertEqual(sink._opp_pending, {})

    def test_flashback_cleanup_and_trim_before_replayed_laps(self) -> None:
        uid = to_pg_session_uid(UID)
        sink = _sink_with([])
        sink._observe_opponents(parse_f1_packet(_laps({0: ov.CarFrame(4, 90_000, 1)}, t=300.0, frame=10)), uid)
        conn = _Conn()
        sink._apply_flashback(conn, uid, 250.0)
        sql = " ".join(s for _, s, _ in conn.log)
        self.assertIn("DELETE FROM session_event WHERE session_uid = %s AND session_time > %s AND event_type <> 'FLBK'", sql)
        self.assertIn("DELETE FROM opponent_result", sql)
        self.assertIn("DELETE FROM opponent_stint WHERE session_uid = %s", sql)

        sink._observe_opponents(parse_f1_packet(_laps({0: ov.CarFrame(3, 89_500, 1)}, t=250.0, frame=20)), uid)
        sink._observe_opponents(parse_f1_packet(_history(car=0, laps=[(90_000, 27_000, 33_000, 30_000, 0x0F)], stints=[(255, 18, 18)])), uid)
        conn = _Conn()
        self.assertTrue(sink._flush_opponents(conn))
        order = [s for _, s, _ in conn.log]
        self.assertEqual(order[:2], [REWIND_DELETE_SQL, REWIND_CLEAR_SQL])
        self.assertEqual(conn.log[0][2], [(uid, 0, 3)])
        self.assertTrue(any("INTO opponent_lap" in s for s in order[2:]))
        self.assertEqual(sink._opp_rewinds, [])

    def test_lost_connection_keeps_the_trim(self) -> None:
        sink = _sink_with([])
        sink._opp_rewinds = [(1, 0, 3)]
        self.assertFalse(sink._flush_opponents(_Conn(fail_on=lambda sql, row: True, broken=True)))
        self.assertEqual(sink._opp_rewinds, [(1, 0, 3)])

    def test_rewind_clear_keeps_the_start_tyre(self) -> None:
        self.assertNotIn("compound_actual_start", REWIND_CLEAR_SQL)
        self.assertIn("pitted = NULL", REWIND_CLEAR_SQL)
        self.assertIn("lap_time_ms = NULL", REWIND_CLEAR_SQL)

    def test_upsert_merges_laps_and_replaces_stints(self) -> None:
        self.assertIn("lap_time_ms = COALESCE(EXCLUDED.lap_time_ms, opponent_lap.lap_time_ms)", upsert_sql("opponent_lap"))
        self.assertIn("end_lap = EXCLUDED.end_lap", upsert_sql("opponent_stint"))
        for table in OPPONENT_TABLES:
            self.assertIn("ON CONFLICT", upsert_sql(table))


if __name__ == "__main__":
    unittest.main()
