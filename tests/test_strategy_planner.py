"""Offline planner, custom-plan costs, and saved strategies. No database and no UDP."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from telemetry.prerace_strategy import build_prerace
from telemetry.strategy_model import StrategyPrior
from telemetry.strategy_planner import (
    compatibility,
    copy_strategy,
    delete_strategy,
    evaluate_plan,
    fresh_live_spec,
    offline_spec,
    preset_laps,
    recalculate_strategy,
    rename_strategy,
    save_strategy,
)


def _prior() -> StrategyPrior:
    return StrategyPrior(None, 80.0, None, 1.4, None, [1, 2, 3, 4], ["Mexico", "Austria"], 8, 40)


def _mexico() -> dict:
    spec = offline_spec(
        {
            "track_id": 19,
            "distance": "100%",
            "start_compound": 17,
            "set_counts": {"16": 1, "17": 2, "18": 1},
            "allocation_source": "specified",
            "pit_loss_ms": 20850,
        }
    )
    spec["slope_ms"] = 90
    spec["wear_rate_pct"] = 1.4
    document = build_prerace(spec, _prior())
    document["config"] = spec
    return document


class DistanceTests(unittest.TestCase):
    def test_mexico_presets_match_the_race_distance_tests(self) -> None:
        self.assertEqual(preset_laps(19, "100%")["laps"], 71)
        self.assertEqual(preset_laps(19, "50%")["laps"], 36)
        self.assertEqual(preset_laps(19, "25%")["laps"], 18)
        self.assertIn(35, preset_laps(19, "50%")["also_accepted"])

    def test_a_circuit_without_a_full_distance_has_no_preset(self) -> None:
        self.assertIsNone(preset_laps(21, "100%"))

    def test_offline_mexico_does_not_read_telemetry(self) -> None:
        spec = offline_spec({"track_id": 19, "distance": "100%", "start_compound": 17})
        self.assertEqual(spec["total_laps"], 71)
        self.assertEqual(spec["allocation_source"], "assumed_c5_c4_c3")
        self.assertEqual(spec["weather_scenario"], "dry_green_flag")
        self.assertNotIn("session_uid", spec)

    def test_wet_weather_is_refused(self) -> None:
        spec = offline_spec({"track_id": 19, "distance": "100%", "start_compound": 17, "weather": 4})
        self.assertIn("Wet", spec["error"])

    def test_intermediate_start_is_refused(self) -> None:
        spec = offline_spec({"track_id": 19, "distance": "100%", "start_compound": 7})
        self.assertIn("dry degradation", spec["error"])

    def test_custom_lap_count_is_used_as_entered(self) -> None:
        spec = offline_spec({"track_id": 19, "distance": "custom", "total_laps": 40, "start_compound": 17})
        self.assertEqual(spec["total_laps"], 40)
        self.assertEqual(spec["distance_source"], "custom")


class CustomPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.document = _mexico()
        self.reference = [
            {"lap": lap, "compound": code}
            for lap, code in zip(self.document["recommended"]["pit_laps"], self.document["recommended"]["compound_codes"])
        ]

    def _pair(self, rows):
        return [(int(row["lap"]), int(row["compound"])) for row in rows]

    def test_the_reference_itself_is_not_slower(self) -> None:
        result = evaluate_plan(self.document, self._pair(self.reference))
        self.assertTrue(result["ok"])
        self.assertEqual(result["verdict"], "same")
        self.assertEqual(result["time_basis"], "relative")
        self.assertAlmostEqual(sum(result["components_ms"].values()), result["delta_ms"], places=1)

    def test_moving_a_pit_lap_changes_the_cost_and_keeps_the_reference(self) -> None:
        moved = [dict(row) for row in self.reference]
        moved[0]["lap"] = int(moved[0]["lap"]) + 3
        before = list(self.document["recommended"]["pit_laps"])
        result = evaluate_plan(self.document, self._pair(moved), reference=self._pair(self.reference))
        self.assertTrue(result["ok"], result)
        self.assertNotEqual(result["delta_ms"], 0)
        self.assertIn(result["verdict"], ("faster", "slower", "effectively_tied"))
        self.assertEqual(self.document["recommended"]["pit_laps"], before)
        self.assertAlmostEqual(sum(result["components_ms"].values()) + result["residual_ms"], result["delta_ms"], places=1)
        self.assertEqual(len(result["custom_profile"]), 71)
        self.assertEqual(len(result["reference_profile"]), 71)
        pit = int(moved[0]["lap"])
        before_pit = result["custom_profile"][pit - 1]["life_pct"]
        after_pit = result["custom_profile"][pit]["life_pct"]
        self.assertGreater(after_pit, before_pit)

    def test_a_stop_inside_the_minimum_stint_is_rejected(self) -> None:
        if len(self.reference) < 2:
            self.skipTest("the optimized plan has fewer than two stops")
        broken = [dict(row) for row in self.reference]
        broken[1]["lap"] = int(broken[0]["lap"]) + 1
        result = evaluate_plan(self.document, self._pair(broken))
        self.assertFalse(result["ok"])

    def test_a_compound_without_a_spare_set_is_rejected(self) -> None:
        extra = list(self._pair(self.reference))
        extra.append((60, 16))
        result = evaluate_plan(self.document, extra)
        self.assertFalse(result["ok"])
        self.assertTrue(any("spare" in error for error in result["errors"]))

    def test_removing_every_stop_is_illegal_on_a_full_dry_race(self) -> None:
        result = evaluate_plan(self.document, [])
        self.assertFalse(result["ok"])
        self.assertTrue(any("two different" in error for error in result["errors"]))


class LibraryTests(unittest.TestCase):
    def test_save_rename_copy_recalculate_and_delete_keep_the_original(self) -> None:
        document = _mexico()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "saved.json"
            saved = save_strategy({"name": "Mexico dry", "config": document["config"], "optimized": document, "custom": {"stops": []}}, path=path)
            self.assertTrue(saved["ok"])
            item_id = saved["strategy"]["id"]
            renamed = rename_strategy(item_id, "Mexico 100", path=path)
            self.assertEqual(renamed["strategy"]["name"], "Mexico 100")
            copied = copy_strategy(item_id, path=path)
            self.assertNotEqual(copied["strategy"]["id"], item_id)
            first_utc = saved["strategy"]["versions"][0]["utc"]
            updated = recalculate_strategy(item_id, _prior(), path=path)
            self.assertTrue(updated["ok"])
            versions = updated["strategy"]["versions"]
            self.assertGreaterEqual(len(versions), 2)
            self.assertEqual(versions[0]["utc"], first_utc)
            self.assertEqual(versions[0]["optimized"]["recommended"]["pit_laps"], document["recommended"]["pit_laps"])
            self.assertTrue(delete_strategy(item_id, path=path)["ok"])
            self.assertFalse(delete_strategy(item_id, path=path)["ok"])


class LiveBoundaryTests(unittest.TestCase):
    def test_a_stale_packet_is_not_a_live_session(self) -> None:
        stale = fresh_live_spec({"session_uid": 5, "session": {"total_laps": 71, "track_id": 19}, "tyre_data": {"tyre_compound_actual": 17}}, 60)
        self.assertTrue(stale["stale"])
        missing = fresh_live_spec({}, None)
        self.assertTrue(missing["stale"])

    def test_a_fresh_packet_is_readable(self) -> None:
        live = fresh_live_spec(
            {"session_uid": 5, "session": {"total_laps": 71, "track_id": 19, "track_name": "Mexico"}, "tyre_data": {"tyre_compound_actual": 17}},
            1,
        )
        self.assertFalse(live["stale"])
        self.assertEqual(live["total_laps"], 71)

    def test_compatibility_names_the_mismatch_and_does_not_promote(self) -> None:
        saved = {"config": {"track_id": 19, "total_laps": 71, "start_compound": 17}}
        same = compatibility(saved, {"stale": False, "track_id": 19, "total_laps": 71, "start_compound": 17})
        self.assertEqual(same["status"], "compatible")
        self.assertFalse(same["operational_promoted"])
        other = compatibility(saved, {"stale": False, "track_id": 17, "total_laps": 71, "start_compound": 16})
        self.assertEqual(other["status"], "different")
        self.assertIn("circuit", other["reasons"])
        self.assertIn("starting_compound", other["reasons"])
        quiet = compatibility(saved, {"stale": True, "reason": "No current UDP session."})
        self.assertEqual(quiet["status"], "no_live_session")

    def test_a_provisional_circuit_is_not_a_live_session(self) -> None:
        saved = {"config": {"track_id": 19, "total_laps": 71, "start_compound": 17}}
        same = compatibility(
            saved,
            {"stale": True, "reason": "No current UDP session."},
            provisional={"phase": "pre_race_provisional", "user_choice": {"track_id": 19, "track_name": "Mexico"}},
        )
        self.assertEqual(same["status"], "provisional_track_match")
        self.assertEqual(same["identity"], "provisional")
        self.assertFalse(same["bound_to_session"])
        self.assertFalse(same["operational_promoted"])
        self.assertIn("not a live session", same["note"])
        other = compatibility(
            saved,
            {"stale": True, "reason": "No current UDP session."},
            provisional={"phase": "pre_race_provisional", "user_choice": {"track_id": 17, "track_name": "Austria"}},
        )
        self.assertEqual(other["status"], "provisional_track_differs")
        self.assertFalse(other["operational_promoted"])
        untouched = compatibility(saved, {"stale": True, "reason": "No current UDP session."})
        self.assertEqual(untouched["status"], "no_live_session")


class BenchmarkTests(unittest.TestCase):
    def test_mexico_100_search_stays_under_a_second(self) -> None:
        spec = offline_spec({"track_id": 19, "distance": "100%", "start_compound": 17, "pit_loss_ms": 20850})
        spec["slope_ms"] = 90
        spec["wear_rate_pct"] = 1.4
        started = time.perf_counter()
        document = build_prerace(spec, _prior())
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 1.0)
        self.assertLess(document["search_ms"], 1000)
        self.assertIn(document["recommended"]["stops"], (1, 2, 3, 4))
        self.assertEqual(document["time_basis"], "relative")


if __name__ == "__main__":
    unittest.main()
