"""Shadow rejoin and opponent strategy. No production database writes."""
from __future__ import annotations

import json
import sys
import queue
import tempfile
import threading
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.opponent_strategy_shadow import evaluate_strategy  # noqa: E402
from telemetry.pit_rejoin_shadow import predict_rejoin  # noqa: E402
from telemetry.shadow_strategy_worker import ShadowStrategyWorker  # noqa: E402


def _car(idx, pos, leader_ms, front_ms, lap_ms, *, source="observed_udp", usable=True, lap=11, age=3, compound=16, in_pit=False, stale=False):
    return {
        "vehicle_idx": idx,
        "position": pos,
        "gap_source": source,
        "gap_usable": usable,
        "strategy_gap_to_leader_ms": leader_ms,
        "delta_to_leader_ms": leader_ms,
        "delta_to_car_in_front_ms": front_ms,
        "last_lap_time_ms": lap_ms,
        "current_lap_num": lap,
        "tyre_age_laps": age,
        "compound_actual": compound,
        "in_pit": in_pit,
        "stale": stale,
    }


def _snap(*, total=71, lap=10, player_pos=5, player_gap=800, player_lap=90000, opponents, sc="none", fresh=80000):
    return {
        "session_uid": 42,
        "completed_lap": lap,
        "total_laps": total,
        "telemetry_current_lap": lap + 1,
        "safety_car_status": sc,
        "pit_loss_s": 20.855,
        "reference": {"pit_rejoin_position_game": 9},
        "player": {
            "vehicle_idx": 21,
            "position": player_pos,
            "gap_source": "observed_udp",
            "gap_to_car_in_front_ms": player_gap,
            "last_lap_time_ms": player_lap,
        },
        "forecast": {
            "source": "phase5",
            "current_pace_ms": player_lap,
            "fresh_pace_ms": fresh,
            "degradation_ms_per_lap": 0,
        },
        "opponents": opponents,
    }


class RejoinTests(unittest.TestCase):
    def test_clean_air_does_not_drop_places(self) -> None:
        snap = _snap(
            player_pos=2,
            player_gap=5000,
            opponents=[
                _car(1, 1, 0, 0, 88000),
                _car(4, 3, 40000, 35000, 91000),
            ],
        )
        out = predict_rejoin(snap, pit_entry_lap=11, pit_loss_s=20.0, pit_loss_evidence={"source": "pit_loss_v1", "reliability": "fallback", "n_stops": 0})
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["predicted_rejoin_position"], 2)
        self.assertEqual(out["traffic_risk"], "clean_air")
        self.assertEqual(out["game_rejoin_position"], 9)
        self.assertNotEqual(out["predicted_rejoin_position"], out["game_rejoin_position"])
        self.assertEqual(out["evidence_quality"], "measured_gaps_fallback_pit_loss")
        self.assertGreater(out["rejoin_position_range"][1] - out["rejoin_position_range"][0], -1)

    def test_close_car_behind_passes_during_the_stop(self) -> None:
        snap = _snap(
            player_pos=5,
            player_gap=1000,
            opponents=[
                _car(2, 4, 9000, 500, 90000),
                _car(3, 6, 11000, 1000, 91000),
            ],
        )
        out = predict_rejoin(snap, pit_entry_lap=11, pit_loss_s=3.0)
        self.assertEqual(out["predicted_rejoin_position"], 6)
        self.assertEqual(out["car_ahead"]["vehicle_idx"], 3)

    def test_estimated_and_stale_gaps_are_not_measured(self) -> None:
        snap = _snap(
            player_pos=2,
            player_gap=500,
            opponents=[
                _car(1, 1, 0, 0, 88000),
                _car(4, 3, 800, 300, 91000, source="estimated_from_distance", usable=False),
                _car(5, 4, 900, 100, 91000, stale=True, usable=False),
            ],
        )
        out = predict_rejoin(snap, pit_entry_lap=11, pit_loss_s=20.0)
        self.assertEqual(out["predicted_rejoin_position"], 2)
        self.assertEqual(out["counts"]["estimated_not_used"], 1)

    def test_different_lap_car_is_not_a_rival(self) -> None:
        snap = _snap(
            player_pos=2,
            player_gap=500,
            opponents=[
                _car(1, 1, 0, 0, 88000),
                _car(8, 3, 1000, 500, 90000, lap=2),
            ],
        )
        out = predict_rejoin(snap, pit_entry_lap=11, pit_loss_s=20.0)
        self.assertEqual(out["predicted_rejoin_position"], 2)
        self.assertEqual(out["different_lap_opponents"], [8])

    def test_missing_player_gap_abstains(self) -> None:
        snap = _snap(player_pos=3, opponents=[_car(1, 2, 1000, 1000, 90000)])
        snap["player"]["gap_source"] = "unavailable"
        out = predict_rejoin(snap, pit_entry_lap=11, pit_loss_s=20.0)
        self.assertEqual(out["status"], "insufficient_evidence")

    def test_pit_entry_on_the_final_lap_is_rejected(self) -> None:
        snap = _snap(total=12, lap=11, opponents=[_car(1, 1, 0, 0, 88000)])
        snap["player"]["position"] = 2
        out = predict_rejoin(snap, pit_entry_lap=12, pit_loss_s=20.0)
        self.assertEqual(out["status"], "not_eligible")

    def test_slower_car_ahead_of_the_slot_bounds_one_lap(self) -> None:
        snap = _snap(
            player_pos=5,
            player_gap=1000,
            player_lap=88000,
            opponents=[_car(2, 4, 9000, 400, 89000)],
        )
        out = predict_rejoin(snap, pit_entry_lap=11, pit_loss_s=0.4)
        self.assertEqual(out["traffic_risk"], "slower_traffic")
        self.assertEqual(out["bounded_delay_ms"], 1000)


class StrategyTests(unittest.TestCase):
    def _field(self, **kwargs):
        opponents = [
            _car(1, 4, 2000, 2000, 90000),
            _car(9, 6, 5000, 800, 90000),
        ]
        kwargs.setdefault("player_pos", 5)
        kwargs.setdefault("player_gap", 400)
        return _snap(opponents=opponents, **kwargs)

    def test_five_lap_race_is_not_an_undercut(self) -> None:
        out = evaluate_strategy(self._field(total=5, lap=2), pit_loss_s=20.855)
        self.assertEqual(out["recommendation"], "not_eligible")

    def test_positional_undercut_is_not_just_a_faster_stop(self) -> None:
        out = evaluate_strategy(self._field(fresh=70000), pit_loss_s=20.0)
        self.assertEqual(out["recommendation"], "undercut_opportunity")
        self.assertEqual(out["outcome_kind"], "plausible_positional_undercut")
        kinds = {row["outcome_kind"] for cand in out["candidates"] for row in cand["scenarios"]}
        self.assertIn("plausible_positional_undercut", kinds)

    def test_faster_stop_that_stays_behind_is_not_an_undercut(self) -> None:
        snap = self._field(fresh=89000, player_gap=20000)
        out = evaluate_strategy(snap, pit_loss_s=20.0)
        self.assertEqual(out["recommendation"], "hold_strategy")
        self.assertNotEqual(out["outcome_kind"], "plausible_positional_undercut")

    def test_safety_car_abstains(self) -> None:
        out = evaluate_strategy(self._field(sc="safety_car"), pit_loss_s=20.0)
        self.assertEqual(out["recommendation"], "not_eligible")

    def test_leader_without_a_car_ahead_uses_the_car_behind(self) -> None:
        snap = _snap(
            player_pos=1,
            player_gap=0,
            opponents=[_car(4, 2, 600, 600, 91000)],
            fresh=70000,
        )
        snap["player"]["gap_source"] = "observed_udp"
        out = evaluate_strategy(snap, pit_loss_s=20.0)
        self.assertEqual(out["target"]["role"], "car_behind")
        self.assertNotEqual(out["recommendation"], "undercut_opportunity")


class WorkerTests(unittest.TestCase):
    def test_result_is_written_without_touching_the_decision(self) -> None:
        tel = {
            "session_uid": 42,
            "session_time": 100.0,
            "player_car_index": 21,
            "cars_progress_session_time": 100.0,
            "lap": {"current_lap_num": 3},
            "session": {"track_id": 19, "track_name": "Mexico", "total_laps": 5, "safety_car_status": 0},
            "cars_progress": [
                {"index": 21, "position": 2, "position_source": "observed_udp", "delta_source": "observed_udp", "delta_to_leader_ms": 500, "delta_to_car_in_front_ms": 500, "result_status": 2, "current_lap_num": 3, "last_lap_time_ms": 80000, "pit_status": 0},
                {"index": 3, "position": 1, "position_source": "observed_udp", "delta_source": "observed_udp", "delta_to_leader_ms": 0, "delta_to_car_in_front_ms": 0, "result_status": 2, "current_lap_num": 3, "last_lap_time_ms": 79000, "pit_status": 0},
            ],
            "cars_compounds": [
                {"index": 21, "tyre_compound_actual": 16, "tyres_age_laps": 2},
                {"index": 3, "tyre_compound_actual": 16, "tyres_age_laps": 2},
            ],
            "participants": [
                {"vehicle_idx": 21, "your_telemetry": 1, "driver_id": 1, "team_id": 1},
                {"vehicle_idx": 3, "your_telemetry": 1, "driver_id": 2, "team_id": 2},
            ],
        }
        decision = {"action": "ATTACK"}
        with tempfile.TemporaryDirectory() as tmp:
            worker = ShadowStrategyWorker(Path(tmp), inline=True)
            status = worker.submit(
                {
                    "telemetry": tel,
                    "completed_lap": 2,
                    "player_lap_time_ms": 80000,
                    "forecast": {"available": True, "lap": 2},
                    "pit_loss": {"pit_loss_ms": 20855, "source": "pit_loss_v1", "reliability": "fallback", "n_stops": 0},
                    "decision_action": decision["action"],
                    "total_laps": 5,
                    "session_uid": 42,
                }
            )
            self.assertEqual(decision, {"action": "ATTACK"})
            self.assertEqual(status, "written")
            row = json.loads((Path(tmp) / "session_42" / "shadow_strategy.jsonl").read_text(encoding="utf-8"))
            self.assertEqual(row["strategy"]["recommendation"], "not_eligible")
            self.assertEqual(row["rejoin"]["status"], "ok")
            self.assertEqual(row["rejoin"]["mode"], "shadow")

    def test_full_queue_drops_without_raising(self) -> None:
        worker = ShadowStrategyWorker(Path("."), enabled=True)
        worker._thread = threading.current_thread()
        worker._queue = queue.Queue(1)
        worker._queue.put_nowait({"completed_lap": 1})
        status = worker.submit({"completed_lap": 2, "telemetry": {}})
        self.assertEqual(status, "dropped")
        self.assertEqual(worker.dropped, 1)

    def test_second_write_of_the_same_lap_is_a_duplicate(self) -> None:
        tel = {
            "session_uid": 7,
            "session_time": 10.0,
            "player_car_index": 21,
            "cars_progress_session_time": 10.0,
            "lap": {"current_lap_num": 2},
            "session": {"total_laps": 5, "safety_car_status": 0, "track_id": 19, "track_name": "Mexico"},
            "cars_progress": [
                {"index": 21, "position": 1, "position_source": "observed_udp", "delta_source": "observed_udp", "delta_to_leader_ms": 0, "delta_to_car_in_front_ms": 0, "result_status": 2, "current_lap_num": 2, "last_lap_time_ms": 80000, "pit_status": 0},
            ],
            "cars_compounds": [{"index": 21, "tyre_compound_actual": 16, "tyres_age_laps": 1}],
            "participants": [{"vehicle_idx": 21, "your_telemetry": 1, "driver_id": 1, "team_id": 1}],
        }
        job = {
            "telemetry": tel, "completed_lap": 1, "player_lap_time_ms": 80000,
            "forecast": None, "pit_loss": {"pit_loss_ms": 20000, "source": "pit_loss_v1", "reliability": "fallback", "n_stops": 0},
            "decision_action": "STAY_OUT", "total_laps": 5, "session_uid": 7,
        }
        with tempfile.TemporaryDirectory() as tmp:
            worker = ShadowStrategyWorker(Path(tmp), inline=True)
            self.assertEqual(worker.submit(job), "written")
            self.assertEqual(worker.submit(job), "duplicate")
            text = (Path(tmp) / "session_7" / "shadow_strategy.jsonl").read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(text), 1)


class PaceAndHorizonTests(unittest.TestCase):
    def test_a_faster_car_behind_can_pass_during_the_in_lap(self) -> None:
        snap = _snap(
            player_pos=2,
            player_gap=4000,
            player_lap=90000,
            opponents=[
                _car(1, 1, 0, 0, 90000),
                _car(6, 3, 8000, 4000, 86000),
            ],
        )
        frozen_gap = 8000 - 4000
        self.assertGreater(frozen_gap, 3000)
        out = predict_rejoin(snap, pit_entry_lap=11, pit_loss_s=3.0)
        self.assertTrue(out["pace_applied"])
        self.assertEqual(out["predicted_rejoin_position"], 3)
        self.assertEqual(out["pit_exit_position"], 3)
        self.assertEqual(out["classification_position"], 2)

    def test_long_race_horizon_leaves_laps_after_the_latest_stop(self) -> None:
        from telemetry.opponent_strategy_shadow import comparison_window

        horizon, offsets, label = comparison_window(10, 71)
        self.assertEqual((horizon, offsets, label), (8, [1, 2, 3], "full"))
        out = evaluate_strategy(
            _snap(
                total=71,
                lap=10,
                fresh=70000,
                opponents=[_car(1, 4, 2000, 2000, 90000), _car(9, 6, 5000, 800, 90000)],
            ),
            pit_loss_s=20.0,
        )
        posts = [c["post_pit_laps_in_horizon"] for c in out["candidates"]]
        self.assertEqual(posts, [7, 6, 5])
        self.assertTrue(all(c["traffic_delay_in_ranking"] is False for c in out["candidates"]))
