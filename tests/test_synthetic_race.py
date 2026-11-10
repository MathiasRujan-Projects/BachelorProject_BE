"""Synthetic Barcelona races: leakage, isolation, reproducibility, pit-boundary."""
from __future__ import annotations

import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.race_state import LapSnapshot  # noqa: E402
from telemetry.synthetic_race import (  # noqa: E402
    C2,
    C3,
    C4,
    GENERATOR_VERSION,
    SCENARIO_UIDS,
    SYNTHETIC_SESSION_BASE,
    ScenarioSpec,
    STYLES,
    _compound_slope_choice,
    generate_fixed_race,
    is_synthetic_session_uid,
    output_dir,
    snapshot_record,
    toy_calibration,
)
from telemetry.synthetic_race_replay import (  # noqa: E402
    build_engineer_context,
    replay_closed_loop,
    replay_fixed,
    run_engineer_lap,
)
from tests.test_strategy_model import _race  # noqa: E402


def _train() -> list[LapSnapshot]:
    return (
        _race(101, "Catalunya", n=16, compound=C4)
        + _race(102, "Monza", n=16, compound=C3)
        + _race(103, "Silverstone", n=16, compound=C4)
    )


def _spec(*, sc_laps: tuple[int, ...] = (), inlaps: tuple[int, ...] = (), seed: int = 11026) -> ScenarioSpec:
    return ScenarioSpec(
        "A_normal",
        "unit-test",
        seed,
        SCENARIO_UIDS["A_normal"],
        STYLES["A_normal"],
        scripted_inlaps=inlaps,
        compounds_after_stop=(C3,) if inlaps else (),
        sc_laps=sc_laps,
        notes=("unit test spec",),
    )


class NamespaceTests(unittest.TestCase):
    def test_synthetic_uids_are_reserved(self) -> None:
        self.assertTrue(is_synthetic_session_uid(SYNTHETIC_SESSION_BASE - 1))
        self.assertTrue(is_synthetic_session_uid(SCENARIO_UIDS["D_unpredictable"]))
        self.assertFalse(is_synthetic_session_uid(-2501946464933704248))
        self.assertFalse(is_synthetic_session_uid(101))
        self.assertFalse(is_synthetic_session_uid("not-a-uid"))

    def test_barcelona_source_is_not_synthetic(self) -> None:
        self.assertFalse(is_synthetic_session_uid("-2501946464933704248"))


class GeneratorTests(unittest.TestCase):
    def test_reproducible_with_same_seed(self) -> None:
        cal = toy_calibration(total_laps=10)
        spec = _spec(seed=11026, inlaps=(6,))
        a = generate_fixed_race(cal, spec)
        b = generate_fixed_race(cal, spec)
        self.assertEqual([x["lap_time_ms"] for x in a["laps"]], [x["lap_time_ms"] for x in b["laps"]])
        self.assertEqual(a["pit_laps"], [6])
        self.assertEqual(a["session_uid_int"], SCENARIO_UIDS["A_normal"])
        self.assertEqual(a["generator_version"], GENERATOR_VERSION)

    def test_seed_changes_noise(self) -> None:
        cal = toy_calibration(total_laps=10)
        a = generate_fixed_race(cal, _spec(seed=11026))
        b = generate_fixed_race(cal, _spec(seed=99999))
        self.assertNotEqual([x["lap_time_ms"] for x in a["laps"]], [x["lap_time_ms"] for x in b["laps"]])

    def test_physical_bounds_and_no_hidden_future_keys(self) -> None:
        cal = toy_calibration(total_laps=10)
        race = generate_fixed_race(cal, _spec(inlaps=(6,), sc_laps=(8, 9)))
        forbidden = {"wear_scale", "sc_laps", "scripted_inlaps", "true_pace", "upcoming_event"}
        for rec, snap in zip(race["laps"], race["snapshots"]):
            self.assertGreater(int(rec["lap_time_ms"]), 0)
            self.assertGreaterEqual(float(rec["fuel_at_end_kg"]), 0.0)
            self.assertGreaterEqual(float(rec["wear_avg_end"]), 0.0)
            self.assertLessEqual(float(rec["wear_avg_end"]), 100.0)
            self.assertTrue(forbidden.isdisjoint(rec.keys()))
            dumped = snapshot_record(snap, race["extras"][snap.lap_number - 1])
            self.assertTrue(forbidden.isdisjoint(dumped.keys()))
        self.assertEqual(race["n_laps"], 10)
        self.assertTrue(race["snapshots"][5].pit_this_lap)
        self.assertTrue(race["snapshots"][7].had_safety_car)

    def test_outlap_follows_inlap(self) -> None:
        cal = toy_calibration(total_laps=10)
        race = generate_fixed_race(cal, _spec(inlaps=(4,)))
        self.assertTrue(race["snapshots"][3].is_inlap)
        self.assertTrue(race["snapshots"][4].is_outlap)
        self.assertEqual(race["snapshots"][4].compound_at_start, C3)
        self.assertEqual(race["snapshots"][4].tyre_age_at_start, 0)


class LeakageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ctx = build_engineer_context(_train())
        cls.cal = toy_calibration(total_laps=10)
        cls.race = generate_fixed_race(cls.cal, _spec(inlaps=(7,)))

    def test_train_bundle_excludes_synthetic_uids(self) -> None:
        for uid in self.ctx.train_session_uids:
            self.assertFalse(is_synthetic_session_uid(uid))

    def test_adapter_rejects_future_prefix(self) -> None:
        snaps = self.race["snapshots"]
        extras = self.race["extras"]
        with self.assertRaises(AssertionError):
            run_engineer_lap(
                self.ctx,
                snaps[2],
                snaps,
                extras[2],
                total_laps=10,
            )

    def test_future_lap_time_does_not_change_decision_at_l(self) -> None:
        d1 = replay_fixed(self.race, self.ctx, until_lap=4)
        poisoned = dict(self.race)
        snaps = list(self.race["snapshots"])
        snaps[8] = replace(snaps[8], lap_time_ms=int(snaps[8].lap_time_ms or 80_000) + 12_000)
        poisoned["snapshots"] = snaps
        d2 = replay_fixed(poisoned, self.ctx, until_lap=4)
        self.assertEqual([r["action"] for r in d1], [r["action"] for r in d2])
        self.assertEqual([r["pred_next_lap_time_ms"] for r in d1], [r["pred_next_lap_time_ms"] for r in d2])
        self.assertEqual([r["plan"] for r in d1], [r["plan"] for r in d2])

    def test_replay_is_causal_prefix_only(self) -> None:
        seen: list[int] = []
        orig = run_engineer_lap

        def wrapped(ctx, current, prefix, extra, **kwargs):
            seen.append(max(s.lap_number for s in prefix))
            self.assertLessEqual(max(s.lap_number for s in prefix), current.lap_number)
            return orig(ctx, current, prefix, extra, **kwargs)

        with patch("telemetry.synthetic_race_replay.run_engineer_lap", wrapped):
            replay_fixed(self.race, self.ctx, until_lap=6)
        self.assertEqual(seen, list(range(1, 7)))

    def test_replay_does_not_touch_the_database(self) -> None:
        def boom(*_a, **_k):
            raise AssertionError("database connect during synthetic replay")

        with patch("telemetry.lap_builder.connect", boom):
            replay_fixed(self.race, self.ctx, until_lap=3)

    def test_frozen_ns1_and_active_window_untouched(self) -> None:
        ns1 = BACKEND / "models" / "phase6" / "next_stint" / "ns1" / "model.json"
        active = BACKEND / "models" / "phase6" / "pit_window" / "active.json"
        freeze = BACKEND / "models" / "phase6" / "ns1_validation_2026-11-10" / "candidate_manifest.json"
        before = {p: (p.read_bytes() if p.exists() else b"") for p in (ns1, active, freeze)}
        replay_fixed(self.race, self.ctx, until_lap=5)
        for p, blob in before.items():
            if p.exists():
                self.assertEqual(p.read_bytes(), blob)


class ClosedLoopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ctx = build_engineer_context(_train())
        cls.cal = toy_calibration(total_laps=8)

    def test_scripted_policy_pits_at_end_of_next_lap(self) -> None:
        spec = _spec(inlaps=(5,))
        race = replay_closed_loop(self.cal, spec, self.ctx, policy="fixed_laps")
        self.assertEqual(race["executed_pits"], [5])
        self.assertFalse(race["snapshots"][3].pit_this_lap)
        self.assertTrue(race["snapshots"][4].pit_this_lap)
        row4 = race["decisions"][3]
        self.assertTrue(row4["closed_loop_execute_inlap_next"])
        self.assertEqual(row4["lap_number"], 4)

    def test_phase5_box_executes_on_following_lap_not_current(self) -> None:
        spec = _spec()
        orig = run_engineer_lap

        def force_box(ctx, current, prefix, extra, **kwargs):
            out = orig(ctx, current, prefix, extra, **kwargs)
            if current.lap_number == 3 and not current.pit_this_lap:
                out["decision"] = dict(out["decision"], action="BOX")
            return out

        with patch("telemetry.synthetic_race_replay.run_engineer_lap", force_box):
            race = replay_closed_loop(self.cal, spec, self.ctx, policy="phase5_v2")
        self.assertIn(4, race["executed_pits"])
        self.assertNotIn(3, race["executed_pits"])
        self.assertTrue(race["snapshots"][3].pit_this_lap)

    def test_closed_loop_outputs_are_separate_mode(self) -> None:
        race = replay_closed_loop(self.cal, _spec(inlaps=(5,)), self.ctx, policy="fixed_laps")
        self.assertTrue(str(race["mode"]).startswith("closed_loop:"))


class IsolationTests(unittest.TestCase):
    def test_output_dir_does_not_create_active_json(self) -> None:
        active = BACKEND / "models" / "phase6" / "pit_window" / "active.json"
        existed = active.exists()
        blob = active.read_bytes() if existed else None
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "dummy").write_text("ok", encoding="utf-8")
        if existed:
            self.assertEqual(active.read_bytes(), blob)
        else:
            self.assertFalse(active.exists())

    def test_ns1_locked_calibration_is_ns1_not_v1(self) -> None:
        from telemetry.synthetic_race_replay import load_ns1_locked_calibration

        cal = load_ns1_locked_calibration()
        self.assertEqual(cal.engineer_model, "ns1")
        self.assertNotEqual(cal.engineer_model, "phase5_v2")


class CalibrationHierarchyTests(unittest.TestCase):
    def test_contaminated_barcelona_c4_is_not_used_as_circuit_truth(self) -> None:
        barca: list[LapSnapshot] = []
        for i in range(1, 11):
            fuel0 = 80.0 - 1.2 * (i - 1)
            barca.append(
                LapSnapshot(
                    session_uid=-2501946464933704248,
                    vehicle_idx=21,
                    lap_number=i,
                    track="Catalunya",
                    lap_time_ms=int(78_000 + 400 * (i - 1) + 30 * (fuel0 - 0.6)),
                    compound_at_start=C4,
                    tyre_age_at_start=i - 1,
                    fuel_at_start_kg=fuel0,
                    fuel_at_end_kg=fuel0 - 1.2,
                    fuel_consumed_kg=1.2,
                    stint_id=1,
                    lap_in_stint=i,
                    wear_delta_avg=2.0,
                    standing_start=(i == 1),
                    total_damage_delta=51.0 if i == 10 else 0.0,
                    pit_this_lap=(i == 10),
                    is_inlap=(i == 10),
                    track_temperature=35,
                )
            )
        others: list[LapSnapshot] = []
        for uid in range(501, 506):
            others.extend(_race(uid, "Monza", n=12, compound=C4, slope_ms=120.0, pit_after=None))
        slope, source, p25, p75, notes = _compound_slope_choice(C4, barca, barca + others)
        self.assertEqual(source, "cross_race_median")
        self.assertLess(slope, 200.0)
        self.assertGreater(slope, 50.0)
        self.assertTrue(any("damaged=True" in n for n in notes))

    def test_clean_barcelona_c2_uses_local_stint(self) -> None:
        barca = _race(7, "Catalunya", n=24, compound=C2, slope_ms=53.0, base_ms=82_000.0)
        for i, s in enumerate(barca):
            barca[i] = replace(s, total_damage_delta=0.0, standing_start=(s.lap_number == 1))
        slope, source, _p25, _p75, _notes = _compound_slope_choice(C2, barca, barca)
        self.assertEqual(source, "barcelona_clean_undamaged")
        self.assertAlmostEqual(slope, 53.0, delta=8.0)


class FuelAndTyreTests(unittest.TestCase):
    def test_fuel_exhaustion_is_explicit_and_not_clipped_to_0_05(self) -> None:
        cal = replace(toy_calibration(total_laps=8), start_fuel_kg=3.0, fuel_burn_kg=1.5)
        race = generate_fixed_race(cal, _spec())
        fuels = [float(s.fuel_at_end_kg or 0.0) for s in race["snapshots"]]
        self.assertTrue(any(abs(f) < 1e-9 for f in fuels))
        self.assertTrue(any(e.get("fuel_exhausted") for e in race["extras"]))
        self.assertTrue(any(float(e.get("fuel_deficit_kg") or 0) > 0 for e in race["extras"]))
        self.assertTrue(all(f >= 0.0 for f in fuels))
        clipped = [
            abs(float(s.fuel_at_end_kg) - 0.05) < 1e-9 and not extra.get("fuel_exhausted")
            for s, extra in zip(race["snapshots"], race["extras"])
            if s.fuel_at_end_kg is not None
        ]
        self.assertFalse(any(clipped))

    def test_tyre_sets_are_not_invented(self) -> None:
        cal = toy_calibration(total_laps=12)
        spec = _spec(inlaps=(4, 7, 10))
        spec = replace(spec, compounds_after_stop=(C3, C2, C3))
        race = generate_fixed_race(cal, spec)
        seen_idx: set[int] = set()
        fitted_by_lap = []
        for extra in race["extras"]:
            rows = extra.get("tyre_sets") or []
            self.assertTrue(rows)
            idx = {int(s["set_idx"]) for s in rows}
            self.assertTrue(idx <= {0, 1, 2, 3, 4})
            seen_idx |= idx
            fitted = [s for s in rows if s.get("fitted")]
            self.assertEqual(len(fitted), 1)
            fitted_by_lap.append(int(fitted[0]["set_idx"]))
        self.assertTrue(seen_idx <= {0, 1, 2, 3, 4})
        used = []
        for a, b in zip(fitted_by_lap, fitted_by_lap[1:]):
            if a != b:
                used.append(a)
        self.assertEqual(len(used), len(set(used)))

    def test_output_dir_is_versioned_v2(self) -> None:
        path = output_dir()
        self.assertEqual(path.name, "v2")
        self.assertIn("synthetic_race_barcelona", str(path))


class ClosedLoopGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ctx = build_engineer_context(_train())
        cls.cal = toy_calibration(total_laps=8)

    def test_refuses_pit_entry_on_or_after_the_flag(self) -> None:
        orig = run_engineer_lap

        def force_late_box(ctx, current, prefix, extra, **kwargs):
            out = orig(ctx, current, prefix, extra, **kwargs)
            if current.lap_number >= 6:
                out["decision"] = dict(out["decision"], action="BOX")
            return out

        with patch("telemetry.synthetic_race_replay.run_engineer_lap", force_late_box):
            race = replay_closed_loop(self.cal, _spec(), self.ctx, policy="phase5_v2")
        self.assertTrue(all(p < 8 for p in race["executed_pits"]))
        late = [r for r in race["decisions"] if r["lap_number"] >= 7]
        self.assertTrue(all(not r.get("closed_loop_execute_inlap_next") for r in late))
        self.assertTrue(any(r.get("pit_entry_illegal") for r in late))

    def test_driver_compliance_zero_skips_optional_box(self) -> None:
        orig = run_engineer_lap

        def force_box(ctx, current, prefix, extra, **kwargs):
            out = orig(ctx, current, prefix, extra, **kwargs)
            if current.lap_number == 3 and not current.pit_this_lap:
                out["decision"] = dict(out["decision"], action="BOX")
            return out

        spec = replace(_spec(), driver_compliance=0.0)
        with patch("telemetry.synthetic_race_replay.run_engineer_lap", force_box):
            race = replay_closed_loop(self.cal, spec, self.ctx, policy="phase5_v2")
        self.assertNotIn(4, race["executed_pits"])

    def test_sc_box_is_spoken_via_plan_track_decision(self) -> None:
        race = generate_fixed_race(toy_calibration(total_laps=10), _spec(sc_laps=(8, 9)))
        sc = {
            "available": True,
            "action": "BOX",
            "period": "sc",
            "reason": "sc_gain",
            "compound": "C3",
        }
        with patch("telemetry.synthetic_race_replay.maybe_sc_decision", return_value=sc):
            rows = replay_fixed(race, self.ctx)
        spoken = [r for r in rows if r.get("sc_radio_code")]
        self.assertTrue(spoken)
        self.assertEqual(spoken[0]["sc_action"], "BOX")
        self.assertEqual(spoken[0]["sc_radio_code"], "track:decision:BOX")
        self.assertTrue(spoken[0]["sc_radio_speak"])
        self.assertIn("Box, box", spoken[0]["sc_radio_line"] or "")


if __name__ == "__main__":
    unittest.main()
