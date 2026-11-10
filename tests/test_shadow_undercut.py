"""Phase 8.1 synthetic grid, snapshots, and shadow undercut. No database writes."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.race_sim import (  # noqa: E402
    N_CARS,
    PIT_LOSS_MS,
    PLAYER_INDEX,
    build_sim,
    consistency_errors,
    observe,
    raw_lap_ms,
    run_lap,
    run_race,
    traffic_loss_ms,
)
from telemetry.shadow_undercut import UndercutConfig, evaluate  # noqa: E402
from telemetry.shadow_undercut_eval import _branch, evaluate_race  # noqa: E402
from telemetry.strategy_snapshot import (  # noqa: E402
    append_jsonl,
    build_snapshot,
    load_jsonl,
    simulated_forecast,
    write_snapshot_if_table,
)

PROTECTED = (
    "telemetry/live_race_engineer.py",
    "telemetry/decision_engine.py",
    "telemetry/strategy_model.py",
    "telemetry/strategy_sim.py",
    "telemetry/radio_orchestrator.py",
)


class GridTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sim = build_sim(62, 810)

    def test_twenty_two_cars_and_stable_identities(self) -> None:
        self.assertEqual(len(self.sim.cars), 22)
        self.assertEqual(N_CARS, 22)
        self.assertEqual(sum(c.is_player for c in self.sim.cars), 1)
        self.assertEqual(self.sim.player().index, PLAYER_INDEX)
        ids = [c.driver_id for c in self.sim.cars]
        self.assertEqual(len(set(ids)), 22)
        run_race(self.sim)
        self.assertEqual([c.driver_id for c in self.sim.cars], ids)
        self.assertEqual(consistency_errors(self.sim), [])

    def test_repeat_run_matches(self) -> None:
        other = build_sim(62, 810)
        for _ in range(8):
            run_lap(self.sim)
            run_lap(other)
        self.assertEqual(
            [c.lap_times for c in self.sim.cars],
            [c.lap_times for c in other.cars],
        )

    def test_positions_gaps_and_elapsed_time(self) -> None:
        for _ in range(6):
            run_lap(self.sim)
        obs = observe(self.sim)
        positions = sorted(row["position"] for row in obs["cars_progress"])
        self.assertEqual(positions, list(range(1, 23)))
        gaps = sorted(row["delta_to_car_in_front_ms"] for row in obs["cars_progress"])
        self.assertGreaterEqual(min(gaps), 0)
        self.assertEqual(gaps[0], 0)
        for car in self.sim.cars:
            self.assertAlmostEqual(car.elapsed_ms, sum(car.lap_times), delta=1)
            self.assertEqual(car.lap, 6)

    def test_pit_resets_age_and_can_change_compound(self) -> None:
        resets = 0
        changed = 0
        while self.sim.lap < 50:
            before = {c.index: (c.compound, c.stops) for c in self.sim.cars}
            run_lap(self.sim)
            for car in self.sim.cars:
                if car.stops == before[car.index][1] + 1:
                    resets += 1
                    self.assertEqual(car.age, 0)
                    self.assertEqual(car.pit_status, 1)
                    self.assertGreater(car.last_lap_ms, PIT_LOSS_MS)
                    if car.compound != before[car.index][0]:
                        changed += 1
        self.assertGreater(resets, 0)
        self.assertGreater(changed, 0)
        self.assertEqual(consistency_errors(self.sim), [])

    def test_traffic_loss_only_behind_a_slower_car(self) -> None:
        self.assertEqual(traffic_loss_ms(90_000, 200, 91_000), 500)
        self.assertEqual(traffic_loss_ms(90_000, 5_000, 91_000), 0)
        self.assertEqual(traffic_loss_ms(92_000, 200, 91_000), 0)

    def test_observation_hides_the_plan(self) -> None:
        run_lap(self.sim)
        obs = observe(self.sim)
        self.assertNotIn("pit_laps", json.dumps(obs))
        self.assertNotIn("noise", obs)
        self.assertEqual(obs["provenance"], "synthetic")
        self.assertIsNone(obs["session"]["pit_rejoin_position"])
        self.assertEqual(obs["cars_progress"][0]["delta_source"], "simulated_observed")


class SnapshotTests(unittest.TestCase):
    def test_snapshot_is_causal_and_immutable(self) -> None:
        sim = build_sim(62, 810)
        run_lap(sim)
        run_lap(sim)
        obs = observe(sim)
        snap = build_snapshot(obs, completed_lap=2, pit_loss_s=20.855, forecast=simulated_forecast(obs["player"]))
        obs["player"]["position"] = 99
        self.assertNotEqual(snap["player"]["position"], 99)
        self.assertEqual(snap["schema_version"], "strategy_snapshot_v1")
        self.assertEqual(snap["provenance"], "synthetic")
        self.assertIsNone(snap["reference"]["pit_rejoin_position_game"])
        self.assertNotIn(PLAYER_INDEX, [c["vehicle_idx"] for c in snap["opponents"]])
        self.assertEqual(len(snap["opponents"]), 21)
        blob = json.dumps(snap)
        self.assertNotIn("pit_laps", blob)
        self.assertTrue(snap["forecast"]["not_production_phase5"])

    def test_jsonl_is_idempotent(self) -> None:
        sim = build_sim(62, 3)
        run_lap(sim)
        obs = observe(sim)
        snap = build_snapshot(obs, completed_lap=1, pit_loss_s=20.0, forecast=simulated_forecast(obs["player"]))
        path = BACKEND / "models" / "phase8" / "shadow_undercut_v1" / "_tmp_snapshots.jsonl"
        if path.exists():
            path.unlink()
        self.assertTrue(append_jsonl(path, snap))
        self.assertFalse(append_jsonl(path, snap))
        self.assertEqual(len(load_jsonl(path)), 1)
        changed = json.loads(json.dumps(snap))
        changed["player"]["position"] = 1
        self.assertFalse(append_jsonl(path, changed))
        self.assertEqual(load_jsonl(path)[0]["player"]["position"], snap["player"]["position"])
        other = json.loads(json.dumps(snap))
        other["session_uid"] = int(snap["session_uid"]) + 1
        self.assertTrue(append_jsonl(path, other))
        self.assertEqual(len(load_jsonl(path)), 2)
        path.unlink()

    def test_writer_rejects_synthetic_without_a_query(self) -> None:
        class Conn:
            def cursor(self):
                raise AssertionError("synthetic snapshot must not touch the database")

        status = write_snapshot_if_table(Conn(), {"provenance": "synthetic", "session_uid": 1, "completed_lap": 1})
        self.assertEqual(status, "rejected_synthetic")

    def test_writer_does_not_insert_when_the_table_is_absent(self) -> None:
        class Cur:
            def __init__(self):
                self.sql = []

            def execute(self, sql, params=None):
                self.sql.append(sql)
                self._row = None

            def fetchone(self):
                return None

        class Conn:
            def __init__(self):
                self.cur = Cur()

            def cursor(self):
                return self.cur

        conn = Conn()
        status = write_snapshot_if_table(conn, {"session_uid": 1, "completed_lap": 1, "session_time": 1, "schema_version": "strategy_snapshot_v1", "provenance": "live"})
        self.assertEqual(status, "skipped_absent")
        self.assertEqual(len(conn.cur.sql), 1)
        self.assertNotIn("INSERT", conn.cur.sql[0])

    def test_writer_uses_conflict_do_nothing(self) -> None:
        class Cur:
            def __init__(self):
                self.sql = []
                self.rowcount = 1

            def execute(self, sql, params=None):
                self.sql.append(sql)

            def fetchone(self):
                return (1,)

        class Conn:
            def cursor(self):
                return self.cur

            def __init__(self):
                self.cur = Cur()

        conn = Conn()
        write_snapshot_if_table(
            conn,
            {
                "session_uid": 1,
                "completed_lap": 4,
                "session_time": 300.0,
                "schema_version": "strategy_snapshot_v1",
                "provenance": "live",
            },
        )
        insert = conn.cur.sql[-1]
        self.assertIn("ON CONFLICT (session_uid, completed_lap) DO NOTHING", insert)
        self.assertNotIn("opponent_lap", insert)


class UndercutTests(unittest.TestCase):
    def _snap(self, **overrides):
        sim = build_sim(62, 810)
        for _ in range(5):
            run_lap(sim)
        obs = observe(sim)
        snap = build_snapshot(obs, completed_lap=5, pit_loss_s=PIT_LOSS_MS / 1000.0, forecast=simulated_forecast(obs["player"]))
        snap.update(overrides)
        return snap

    def test_estimated_gap_is_withheld(self) -> None:
        snap = self._snap()
        snap["player"]["gap_source"] = "estimated_from_distance"
        out = evaluate(snap)
        self.assertEqual(out["status"], "insufficient_evidence")
        self.assertEqual(out["recommendation"], "insufficient_evidence")
        self.assertEqual(out["evaluator"], "shadow_early_pit_timing")

    def test_final_lap_box_is_rejected(self) -> None:
        snap = self._snap()
        snap["completed_lap"] = 61
        snap["total_laps"] = 62
        out = evaluate(snap)
        self.assertEqual(out["status"], "not_eligible")
        self.assertIsNone(out["recommendation"])
        self.assertNotEqual(out["recommendation"], "insufficient_evidence")

    def test_box_entry_is_the_next_lap(self) -> None:
        snap = self._snap()
        out = evaluate(snap, UndercutConfig())
        if out["status"] == "ok":
            self.assertEqual(out["pit_entry_lap"], snap["completed_lap"] + 1)
            self.assertEqual(out["matched_stop_lap_if_stay"], snap["completed_lap"] + 2)
        else:
            self.assertIn(out["status"], ("withheld", "not_eligible"))

    def test_missing_forecast_withholds(self) -> None:
        snap = self._snap()
        snap["forecast"] = None
        self.assertEqual(evaluate(snap)["status"], "insufficient_evidence")

    def test_deadband_is_a_near_tie_not_missing_evidence(self) -> None:
        snap = self._snap()
        pos = snap["player"]["position"]
        snap["opponents"] = [c for c in snap["opponents"] if c.get("position") == pos - 1]
        snap["forecast"]["fresh_pace_ms"] = snap["forecast"]["current_pace_ms"]
        snap["forecast"]["degradation_ms_per_lap"] = 0
        out = evaluate(snap)
        self.assertEqual(out["recommendation"], "near_tie")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["opponent_undercut_feasibility"], "not_feasible_in_horizon")

    def test_pit_loss_is_not_double_counted(self) -> None:
        snap = self._snap()
        pos = snap["player"]["position"]
        snap["opponents"] = [c for c in snap["opponents"] if c.get("position") == pos - 1]
        later = json.loads(json.dumps(snap))
        later["pit_loss_s"] = snap["pit_loss_s"] + 8
        first = evaluate(snap)
        second = evaluate(later)
        self.assertEqual(first["pit_timing_advantage_s"], second["pit_timing_advantage_s"])
        self.assertTrue(first["pit_loss_counted_once_per_branch"])

    def test_safety_car_is_not_eligible(self) -> None:
        snap = self._snap()
        snap["safety_car_status"] = "vsc"
        self.assertEqual(evaluate(snap)["status"], "not_eligible")

    def test_same_seed_keeps_noise_when_pit_loss_changes(self) -> None:
        a = build_sim(62, 810, pit_loss_ms=16000)
        b = build_sim(62, 810, pit_loss_ms=28000)
        self.assertEqual(a.noise, b.noise)
        self.assertEqual([c.pit_laps for c in a.cars], [c.pit_laps for c in b.cars])

    def test_branches_keep_opponent_plans_and_noise(self) -> None:
        sim = build_sim(62, 810)
        for _ in range(10):
            run_lap(sim)
        box = _branch(sim, 11, 12)
        stay = _branch(sim, 12, 12)
        self.assertEqual(box.player().pit_laps, (11,))
        self.assertEqual(stay.player().pit_laps, (12,))
        for i in range(22):
            if i == PLAYER_INDEX:
                continue
            self.assertEqual(box.cars[i].pit_laps, stay.cars[i].pit_laps)
        self.assertEqual(box.noise, stay.noise)
        self.assertNotEqual(box.player().elapsed_ms, stay.player().elapsed_ms)

    def test_production_modules_are_not_imported(self) -> None:
        for name in ("telemetry/shadow_undercut.py", "telemetry/race_sim.py", "telemetry/strategy_snapshot.py"):
            text = (BACKEND / name).read_text(encoding="utf-8")
            for banned in ("live_race_engineer", "decision_engine", "radio_orchestrator", "strategy_model"):
                self.assertNotIn(f"import {banned}", text, name)
                self.assertNotIn(f"from telemetry.{banned}", text, name)
        for rel in PROTECTED:
            text = (BACKEND / rel).read_text(encoding="utf-8")
            self.assertNotIn("shadow_undercut", text)
            self.assertNotIn("race_sim", text)


class RaceEvalTests(unittest.TestCase):
    def test_full_grid_counterfactuals_stay_paired(self) -> None:
        result = evaluate_race(build_sim(62, 810))
        self.assertEqual(result["consistency_errors"], [])
        self.assertEqual(len(result["snapshots"]), 62)
        self.assertGreater(len(result["decisions"]), 40)
        self.assertTrue(result["decisions"])
        for row in result["decisions"]:
            self.assertTrue(row["counterfactual"]["included"])
            self.assertTrue(row["counterfactual"]["opponents_share_pit_plan"])
            self.assertTrue(row["counterfactual"]["same_noise"])
            self.assertIn(row["counterfactual"]["truth"], ("box", "stay", "tie"))
            self.assertIn(row["recommendation"], ("box_shadow", "stay_out_shadow", "near_tie", "insufficient_evidence"))


if __name__ == "__main__":
    unittest.main()
