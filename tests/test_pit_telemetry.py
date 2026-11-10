"""PHASE 6 item 2: F1 26 tyre sets and pit telemetry — parsing, storage, strategy use."""
from __future__ import annotations

import struct
import sys
import unittest
from dataclasses import replace
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.live_race_engineer import LiveOrchestrator, MemoryLapSource, MemoryProgress  # noqa: E402
from telemetry.parser import (  # noqa: E402
    HEADER_FORMAT,
    LAYOUT_2026,
    PACKET_HEADER_SIZE,
    SESSION_2026_SIZE,
    TYRE_SETS_PACKET_SIZE,
    parse_f1_packet,
)
from telemetry.pg_sink import (  # noqa: E402
    TelemetryPgSink,
    insert_sql_for_schema,
    parsed_to_pg_rows,
)
from telemetry.pit_context import PitContext, TyreSet, load_pit_context  # noqa: E402
from telemetry.strategy_model import fit_prior  # noqa: E402
from telemetry.strategy_sim import (  # noqa: E402
    StintModel,
    assumed_damage_cost,
    default_compounds,
    new_stint_cost,
    simulate,
)
from tests.test_strategy_model import _race  # noqa: E402

UID = 7654321
PLAYER = 21
TOTAL = 40


def _header(packet_id: int, *, fmt: int = 2026, frame: int = 800, session_time: float = 1234.5) -> bytes:
    return struct.pack(HEADER_FORMAT, fmt, 26, 1, 0, 1, packet_id, UID, session_time, frame, frame, PLAYER, 255)


def _tyre_set(actual, visual, wear, available, life, usable, delta, fitted) -> bytes:
    return struct.pack("<BBBBBBBhB", actual, visual, wear, available, 3, life, usable, delta, fitted)


def _tyre_sets_packet(*, car_idx: int = PLAYER, fmt: int = 2026, sets=None, fitted_idx: int = 2, **kw) -> bytes:
    sets = sets if sets is not None else [
        _tyre_set(18, 18, 0, 1, 30, 30, 900, 0),
        _tyre_set(17, 17, 23, 1, 15, 22, -150, 0),
        _tyre_set(16, 16, 41, 0, 6, 14, 0, 1),
        _tyre_set(99, 99, 0, 1, 10, 10, 0, 0),
    ]
    body = bytes([car_idx]) + b"".join(sets) + bytes(10 * (20 - len(sets))) + bytes([fitted_idx])
    packet = _header(12, fmt=fmt, **kw) + body
    assert len(packet) == TYRE_SETS_PACKET_SIZE
    return packet


def _lap_packet_2026(*, timer_active: int, lane_ms: int, stop_ms: int, serve_pen: int = 0) -> bytes:
    size = LAYOUT_2026.lap_data_size
    body = bytearray(size * LAYOUT_2026.max_cars + 2)
    off = PLAYER * size
    struct.pack_into("<II", body, off, 88000, 30000)
    struct.pack_into("<ff", body, off + 20, 300.0, 20000.0)
    body[off + 32] = 6
    body[off + 33] = 18
    body[off + 34] = 1
    body[off + 41] = 1
    body[off + 46] = timer_active
    struct.pack_into("<H", body, off + 47, lane_ms)
    struct.pack_into("<H", body, off + 49, stop_ms)
    body[off + 51] = serve_pen
    return _header(2) + bytes(body)


def _session_packet_2026(
    *, ideal: int = 18, latest: int = 24, rejoin: int = 7, limit: int = 80, session_time: float = 1234.5
) -> bytes:
    body = bytearray(SESSION_2026_SIZE - PACKET_HEADER_SIZE)
    body[3] = 50
    struct.pack_into("<H", body, 4, 5000)
    body[6] = 15
    body[13] = limit
    body[18] = 1
    struct.pack_into("<fb", body, 19, 0.0, 1)
    body[653], body[654], body[655] = ideal, latest, rejoin
    struct.pack_into("<ff", body, 716, 1500.0, 3500.0)
    # The last 8 bytes are not the sector starts in F1 26; make them look plausible to catch a wrong read.
    struct.pack_into("<ff", body, len(body) - 8, 100.0, 200.0)
    return _header(1, session_time=session_time) + bytes(body)


class TyreSetsParserTests(unittest.TestCase):
    def test_player_sets_are_parsed(self) -> None:
        ts = parse_f1_packet(_tyre_sets_packet())["tyre_sets"]
        self.assertEqual(ts["car_idx"], PLAYER)
        self.assertEqual(ts["fitted_idx"], 2)
        self.assertEqual(len(ts["sets"]), 4)
        c4 = ts["sets"][1]
        self.assertEqual(
            (c4["actual_compound"], c4["wear_pct"], c4["available"], c4["life_span_laps"], c4["usable_life_laps"]),
            (17, 23, 1, 15, 22),
        )
        self.assertEqual(c4["lap_delta_ms"], -150)
        self.assertEqual(ts["sets"][2]["fitted"], 1)

    def test_unknown_compound_is_kept_and_marked(self) -> None:
        sets = parse_f1_packet(_tyre_sets_packet())["tyre_sets"]["sets"]
        self.assertFalse(sets[3]["known_compound"])
        self.assertTrue(all(s["known_compound"] for s in sets[:3]))

    def test_other_cars_and_other_games_are_ignored(self) -> None:
        self.assertIsNone(parse_f1_packet(_tyre_sets_packet(car_idx=3)))
        self.assertIsNone(parse_f1_packet(_tyre_sets_packet(fmt=2025)))
        self.assertIsNone(parse_f1_packet(_tyre_sets_packet()[:-5]))

    def test_no_fitted_set_gives_none(self) -> None:
        self.assertIsNone(parse_f1_packet(_tyre_sets_packet(fitted_idx=255))["tyre_sets"]["fitted_idx"])


class PitLapDataTests(unittest.TestCase):
    def test_pit_lane_timers(self) -> None:
        rs = parse_f1_packet(_lap_packet_2026(timer_active=1, lane_ms=15234, stop_ms=2650, serve_pen=1))["race_state"]
        self.assertEqual(rs["pit_lane_timer_active"], 1)
        self.assertEqual(rs["pit_lane_time_ms"], 15234)
        self.assertEqual(rs["pit_stop_timer_ms"], 2650)
        self.assertEqual(rs["pit_stop_should_serve_pen"], 1)
        self.assertEqual(rs["unserved_drive_through_pens"], 1)

    def test_lane_time_only_while_timer_runs(self) -> None:
        rs = parse_f1_packet(_lap_packet_2026(timer_active=0, lane_ms=999, stop_ms=0))["race_state"]
        self.assertIsNone(rs["pit_lane_time_ms"])
        self.assertIsNone(rs["pit_stop_timer_ms"])


class PitSessionTests(unittest.TestCase):
    def test_pit_window_rejoin_and_limit(self) -> None:
        sd = parse_f1_packet(_session_packet_2026())["session_data"]
        self.assertEqual(
            (sd["pit_speed_limit_kph"], sd["pit_window_ideal_lap"], sd["pit_window_latest_lap"], sd["pit_rejoin_position"]),
            (80, 18, 24, 7),
        )

    def test_f1_26_sector_starts_come_from_their_offset(self) -> None:
        sd = parse_f1_packet(_session_packet_2026())["session_data"]
        self.assertEqual((sd["sector2_start_m"], sd["sector3_start_m"]), (1500.0, 3500.0))

    def test_unset_or_impossible_values_are_null(self) -> None:
        sd = parse_f1_packet(_session_packet_2026(ideal=0, latest=200, rejoin=30, limit=0))["session_data"]
        self.assertIsNone(sd["pit_window_ideal_lap"])
        self.assertIsNone(sd["pit_window_latest_lap"])
        self.assertIsNone(sd["pit_rejoin_position"])
        self.assertIsNone(sd["pit_speed_limit_kph"])


class _FakeCursor:
    def __init__(self, log: list) -> None:
        self.log = log
        self.rowcount = 0

    def execute(self, sql, params=None) -> None:
        self.log.append((sql, params))

    def executemany(self, sql, rows) -> None:
        self.log.append((sql, list(rows)))

    def close(self) -> None:
        pass


class _FakeConn:
    def __init__(self) -> None:
        self.log: list = []

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self.log)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


def _sink() -> TelemetryPgSink:
    return TelemetryPgSink(enabled=False, connect_kwargs={})


class StorageRowTests(unittest.TestCase):
    def test_tyre_set_rows_for_pg(self) -> None:
        rows, _meta = parsed_to_pg_rows(parse_f1_packet(_tyre_sets_packet()))
        sets = [r for t, r in rows if t == "tyre_set"]
        self.assertEqual(len(sets), 4)
        self.assertEqual({r["vehicle_idx"] for r in sets}, {PLAYER})
        self.assertEqual({r["fitted_idx"] for r in sets}, {2})
        self.assertEqual(sets[1]["wear_pct"], 23)
        self.assertEqual(sets[0]["session_time"], 1234.5)

    def test_pit_columns_reach_race_state_and_session_condition(self) -> None:
        rows, _ = parsed_to_pg_rows(parse_f1_packet(_lap_packet_2026(timer_active=1, lane_ms=15000, stop_ms=2600)))
        self.assertEqual(dict(rows)["race_state"]["pit_lane_time_ms"], 15000)
        rows, meta = parsed_to_pg_rows(parse_f1_packet(_session_packet_2026()))
        cond = dict(rows)["session_condition"]
        self.assertEqual((cond["pit_window_ideal_lap"], cond["pit_rejoin_position"]), (18, 7))
        self.assertEqual(meta["sector2_start_m"], 1500.0)
        self.assertEqual(meta["game_version"], 2026)

    def test_unmigrated_schema_keeps_old_columns_and_drops_tyre_sets(self) -> None:
        sql = insert_sql_for_schema({})
        self.assertNotIn("tyre_set", sql)
        self.assertNotIn("pit_lane_time_ms", sql["race_state"])
        self.assertNotIn("pit_rejoin_position", sql["session_condition"])
        self.assertIn("sector2_time_ms", sql["race_state"])
        self.assertIn("marshal_zones)s::jsonb", sql["session_condition"])

    def test_migrated_schema_writes_new_columns(self) -> None:
        full = {
            "race_state": {"pit_lane_timer_active", "pit_lane_time_ms", "pit_stop_timer_ms",
                           "pit_stop_should_serve_pen", "unserved_drive_through_pens", "unserved_stop_go_pens"},
            "session_condition": {"pit_speed_limit_kph", "pit_window_ideal_lap", "pit_window_latest_lap",
                                  "pit_rejoin_position"},
            "tyre_set": {"session_uid"},
        }
        sql = insert_sql_for_schema(full)
        self.assertIn("pit_lane_time_ms", sql["race_state"])
        self.assertIn("pit_rejoin_position", sql["session_condition"])
        self.assertIn("INSERT INTO tyre_set", sql["tyre_set"])

    def test_flush_on_old_schema_skips_tyre_sets(self) -> None:
        sink = _sink()
        rows, meta = parsed_to_pg_rows(parse_f1_packet(_tyre_sets_packet()))
        conn = _FakeConn()
        ok = sink._flush(conn, {"tyre_set": [r for t, r in rows if t == "tyre_set"]}, {UID: meta})
        self.assertTrue(ok)
        self.assertFalse(any("INSERT INTO tyre_set" in str(sql) for sql, _ in conn.log))

    def test_identical_tyre_set_snapshot_is_stored_once(self) -> None:
        sink = _sink()
        first, _ = parsed_to_pg_rows(parse_f1_packet(_tyre_sets_packet(frame=800, session_time=100.0)))
        same, _ = parsed_to_pg_rows(parse_f1_packet(_tyre_sets_packet(frame=801, session_time=100.05)))
        sets = [
            _tyre_set(18, 18, 0, 1, 30, 30, 900, 0),
            _tyre_set(17, 17, 24, 1, 15, 22, -140, 0),
            _tyre_set(16, 16, 41, 0, 6, 14, 0, 1),
        ]
        changed, _ = parsed_to_pg_rows(parse_f1_packet(_tyre_sets_packet(sets=sets, frame=900, session_time=190.0)))
        self.assertEqual(len(sink._new_tyre_sets(first)), 4)
        self.assertEqual(sink._new_tyre_sets(same), [])
        self.assertEqual(len(sink._new_tyre_sets(changed)), 3)

    def test_flashback_forgets_the_last_snapshot(self) -> None:
        sink = _sink()
        sink._insert_sql = insert_sql_for_schema({"tyre_set": {"session_uid"}})
        rows, _ = parsed_to_pg_rows(parse_f1_packet(_tyre_sets_packet()))
        sink._new_tyre_sets(rows)
        conn = _FakeConn()
        sink._apply_flashback(conn, UID, 50.0)
        self.assertEqual(len(sink._new_tyre_sets(rows)), 4)
        self.assertTrue(any("DELETE FROM tyre_set" in sql for sql, _ in conn.log))


class DbRoundTripTests(unittest.TestCase):
    """Sink -> Postgres -> live loader, inside one transaction that is rolled back."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._skip_reason = None
        try:
            from telemetry.lap_builder import connect

            conn = connect()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('tyre_set')")
                    if cur.fetchone()[0] is None:
                        cls._skip_reason = "database/10_pit_tyre_sets.sql not applied"
            finally:
                conn.close()
        except Exception as exc:  # pragma: no cover - env dependent
            cls._skip_reason = f"database not reachable: {exc}"

    def setUp(self) -> None:
        if self._skip_reason:
            self.skipTest(self._skip_reason)

    def test_stored_snapshot_is_read_back_without_lookahead(self) -> None:
        import psycopg

        from telemetry.lap_builder import load_pg_kwargs

        class NoCommit:
            def __init__(self, conn) -> None:
                self.conn = conn

            def cursor(self):
                return self.conn.cursor()

            def commit(self) -> None:
                pass

            def rollback(self) -> None:
                self.conn.rollback()

        # Not lap_builder.connect(): that one autocommits, and nothing here may persist.
        conn = psycopg.connect(**load_pg_kwargs())
        self.assertFalse(conn.autocommit)
        try:
            sink = _sink()
            sink._use_schema(conn)
            batches = sink._empty_batches()
            metas: dict = {}
            packets = [
                _session_packet_2026(session_time=120.0),
                _session_packet_2026(rejoin=3, session_time=400.0),
                _tyre_sets_packet(frame=800, session_time=100.0),
                _tyre_sets_packet(
                    sets=[_tyre_set(18, 18, 0, 1, 30, 30, 900, 0), _tyre_set(17, 17, 60, 1, 4, 22, 400, 1)],
                    frame=900,
                    session_time=300.0,
                ),
            ]
            for packet in packets:
                rows, meta = parsed_to_pg_rows(parse_f1_packet(packet))
                metas[meta["session_uid"]] = {k: v if v is not None else metas.get(meta["session_uid"], {}).get(k)
                                              for k, v in meta.items()}
                for table, row in sink._new_tyre_sets(rows):
                    batches[table].append(row)
            wrapped = NoCommit(conn)
            self.assertTrue(sink._flush(wrapped, {k: v for k, v in batches.items() if v}, metas))
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO lap (session_uid, vehicle_idx, lap_number, session_time_start, session_time_end) "
                    "VALUES (%s, %s, 5, 50.0, 150.0)",
                    (UID, PLAYER),
                )
            ctx = load_pit_context(conn, UID, PLAYER, 5)
            self.assertEqual(ctx.tyre_sets_time, 100.0)
            self.assertEqual(len(ctx.tyre_sets), 4)
            self.assertEqual(ctx.spare_sets([16, 17, 18, 19, 20, 21, 22])[17][0].wear_pct, 23.0)
            self.assertEqual((ctx.pit_window_ideal_lap, ctx.rejoin_position, ctx.pit_speed_limit_kph), (18, 7, 80))
        finally:
            conn.rollback()
            conn.close()


def _ctx(spare: dict[int, list[float]], *, rejoin: int | None = None, delta: int = 0) -> PitContext:
    sets = [TyreSet(0, 18, 18, 30.0, True, True)]
    i = 1
    for code, wears in spare.items():
        for w in wears:
            sets.append(TyreSet(i, code, code, w, True, False, life_span_laps=20, usable_life_laps=25, lap_delta_ms=delta))
            i += 1
    return PitContext(tyre_sets=sets, pit_window_ideal_lap=22, pit_window_latest_lap=27, rejoin_position=rejoin)


class StrategyIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))
        self.race = _race(9, "Z", slope_ms=60.0)

    def test_without_tyre_sets_the_assumption_is_labelled(self) -> None:
        r = simulate(self.race[14], self.race, self.prior, total_laps=TOTAL)
        self.assertEqual([c["compound"] for c in r["compounds_considered"]], [17, 18, 19])
        self.assertEqual(r["inputs"]["compounds"], "assumption")
        self.assertEqual(r["inputs"]["set_wear"], "assumption")
        self.assertEqual(r["inputs"]["pit_loss"], "assumption")
        self.assertIsNone(r["game"])

    def test_tyre_sets_replace_the_compound_guess(self) -> None:
        r = simulate(self.race[14], self.race, self.prior, total_laps=TOTAL, pit_context=_ctx({19: [0.0], 20: [0.0]}))
        self.assertEqual([c["compound"] for c in r["compounds_considered"]], [19, 20])
        self.assertEqual(r["inputs"]["compounds"], "telemetry")
        for plan in [r["best"], *r["alternatives"]]:
            self.assertTrue(all(s["compound"] in (19, 20) for s in plan["stops"]))

    def test_a_compound_is_used_at_most_once_per_spare_set(self) -> None:
        heavy = _race(9, "Z", slope_ms=600.0)
        prior = fit_prior(_race(1, "A", slope_ms=600.0) + _race(2, "B", slope_ms=600.0))
        free = simulate(heavy[5], heavy, prior, total_laps=TOTAL, compounds=[17])
        self.assertEqual(free["best"]["n_stops"], 2)
        limited = simulate(heavy[5], heavy, prior, total_laps=TOTAL, pit_context=_ctx({17: [0.0]}))
        for plan in [limited["best"], *limited["alternatives"]]:
            self.assertLessEqual(sum(1 for s in plan["stops"] if s["compound"] == 17), 1)

    def test_used_set_costs_more_than_a_new_one(self) -> None:
        model = StintModel(compound=17, fresh_ms=80_000.0, slope_ms=50.0, wear_rate_pct=2.0)
        new_laps, new_wear, _ = new_stint_cost(model, 10)
        used_laps, used_wear, _ = new_stint_cost(model, 10, wear_start=20.0)
        self.assertAlmostEqual(used_laps - new_laps, 10 * 50.0 * (20.0 / 2.0))
        self.assertEqual(used_wear - new_wear, 20.0)
        new = simulate(self.race[14], self.race, self.prior, total_laps=TOTAL, pit_context=_ctx({17: [0.0]}))
        used = simulate(self.race[14], self.race, self.prior, total_laps=TOTAL, pit_context=_ctx({17: [45.0]}))
        self.assertGreater(used["best"]["total_ms"], new["best"]["total_ms"])

    def test_game_estimates_are_reported_but_do_not_change_costs(self) -> None:
        current = replace(self.race[14], end_position=5)
        hist = self.race[:14] + [current]
        a = simulate(current, hist, self.prior, total_laps=TOTAL, pit_context=_ctx({17: [0.0]}, rejoin=9, delta=-5000))
        b = simulate(current, hist, self.prior, total_laps=TOTAL, pit_context=_ctx({17: [0.0]}, rejoin=2, delta=5000))
        self.assertEqual(a["best"], b["best"])
        self.assertEqual(a["game"]["source"], "game_estimate")
        self.assertEqual(a["game"]["positions_lost_if_box_now"], 4)
        pace = a["game"]["compound_pace"][0]
        self.assertEqual(pace["game_lap_delta_ms"], -5000)
        self.assertIsNotNone(pace["model_lap_delta_ms"])

    def test_c6_is_a_dry_compound_but_not_assumed_from_c5(self) -> None:
        self.assertEqual(default_compounds(22), [16, 22])
        self.assertNotIn(22, default_compounds(16))


class LiveMessageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))
        self.race = _race(9, "Z", slope_ms=60.0)

    def _run(self, contexts=None):
        src = MemoryLapSource(self.race, session_uid=9, vehicle_idx=21, total_laps=TOTAL, pit_contexts=contexts)
        orch = LiveOrchestrator(
            source=src, progress=MemoryProgress(), emit=False,
            strategy_prior=self.prior, damage_cost=assumed_damage_cost(),
        )
        orch.progress.set(9, 21, 14)
        src.complete(15)
        return orch.tick()[0]

    def test_tyre_sets_and_game_estimates_in_the_message(self) -> None:
        r = self._run({15: _ctx({17: [0.0], 19: [12.0, 0.0]}, rejoin=8)})
        self.assertIn("Spare sets:            C4 x1 new, C2 x2 (0/12% worn)   (game tyre sets)", r.message)
        self.assertIn("Game estimate:         window L22-L27, rejoin P8", r.message)
        self.assertIn("compounds telemetry", r.message)
        self.assertEqual(r.strategy["inputs"]["set_wear"], "telemetry")

    def test_without_tyre_sets_the_message_says_assumed(self) -> None:
        r = self._run()
        self.assertIn("(assumed: current +-1, no tyre-set data)", r.message)
        self.assertIn("compounds assumption", r.message)

    def test_context_of_a_later_lap_is_not_used(self) -> None:
        r = self._run({16: _ctx({20: [0.0]})})
        self.assertEqual(r.strategy["inputs"]["compounds"], "assumption")


if __name__ == "__main__":
    unittest.main()
