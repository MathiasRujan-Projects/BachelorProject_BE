"""PHASE 6 item 1: measured pit loss, exclusions, chronology, pooling, promotion, simulator input."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry import pit_loss as pl  # noqa: E402
from telemetry.race_state import LapSnapshot  # noqa: E402
from telemetry.strategy_model import FUEL_EFFECT_MS_PER_KG  # noqa: E402
from telemetry.strategy_sim import LapWing, simulate  # noqa: E402
from tests.test_strategy_model import _race  # noqa: E402
from tests.test_strategy_sim import TOTAL, _prior  # noqa: E402

T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)


def _stop_race(
    uid: int = 1,
    track: str = "A",
    *,
    n: int = 30,
    in_lap: int = 15,
    in_extra: float = 15000.0,
    out_extra: float = 5000.0,
    slope: float = 50.0,
    compound_to: int = 17,
    sc_laps: tuple[int, ...] = (),
    tyre_change: bool = True,
) -> list[LapSnapshot]:
    """Fuel-corrected pace is exactly 80 s + slope * tyre age; the stop adds in_extra + out_extra."""
    laps = []
    for k in range(1, n + 1):
        new = tyre_change and k > in_lap
        age = (k - in_lap - 1) if new else (k - 1)
        fuel0 = 60.0 - 1.5 * (k - 1)
        t = 80000.0 + slope * age + FUEL_EFFECT_MS_PER_KG * (fuel0 - 0.75)
        if k == in_lap:
            t += in_extra
        if k == in_lap + 1:
            t += out_extra
        laps.append(
            LapSnapshot(
                session_uid=uid,
                vehicle_idx=21,
                lap_number=k,
                track=track,
                lap_time_ms=int(round(t)),
                is_inlap=k == in_lap,
                is_outlap=k == in_lap + 1,
                compound_at_start=compound_to if new else 18,
                tyre_age_at_start=age,
                fuel_at_start_kg=fuel0,
                fuel_at_end_kg=fuel0 - 1.5,
                stint_id=2 if new else 1,
                pit_this_lap=k in (in_lap, in_lap + 1),
                had_safety_car=k in sc_laps,
            )
        )
    return laps


def _stop(uid: int, track: str, loss_s: float, day: int) -> pl.StopMeasurement:
    return pl.StopMeasurement(
        session_uid=uid,
        vehicle_idx=21,
        track=track,
        first_seen_at=(T0 + timedelta(days=day)).isoformat(),
        in_lap=20,
        affected_laps=[20, 21],
        compound_from=18,
        compound_to=17,
        status="ok",
        loss_ms=loss_s * 1000.0,
    )


class MeasureTests(unittest.TestCase):
    def test_measured_loss_matches_injected_loss(self) -> None:
        (m,) = pl.measure_stops(_stop_race(), first_seen_at=T0)
        self.assertEqual(m.status, "ok")
        self.assertAlmostEqual(m.loss_ms, 20000.0, delta=2.0)
        self.assertEqual(m.affected_laps, [15, 16])
        self.assertAlmostEqual(m.slope_pre_ms, 50.0, delta=0.5)

    def test_tyre_age_and_fuel_are_not_counted_as_pit_loss(self) -> None:
        (m,) = pl.measure_stops(_stop_race(slope=300.0, in_extra=0.0, out_extra=0.0), first_seen_at=T0)
        self.assertAlmostEqual(m.loss_ms, 0.0, delta=2.0)

    def test_safety_car_stop_is_excluded(self) -> None:
        (m,) = pl.measure_stops(_stop_race(sc_laps=(15,)), first_seen_at=T0)
        self.assertEqual(m.status, "safety_car")
        self.assertIsNone(m.loss_ms)

    def test_wet_tyre_stop_is_excluded(self) -> None:
        (m,) = pl.measure_stops(_stop_race(compound_to=7), first_seen_at=T0)
        self.assertEqual(m.status, "wet_tyres")

    def test_drive_through_is_not_a_stop(self) -> None:
        (m,) = pl.measure_stops(_stop_race(tyre_change=False), first_seen_at=T0)
        self.assertEqual(m.status, "no_tyre_change")

    def test_wing_change_is_excluded(self) -> None:
        wing = {(1, 21, 15): LapWing(30.0, 30.0), (1, 21, 17): LapWing(0.0, 0.0)}
        (m,) = pl.measure_stops(_stop_race(), first_seen_at=T0, wing=wing)
        self.assertEqual(m.status, "front_wing_change")

    def test_stop_without_clean_laps_after_is_excluded(self) -> None:
        (m,) = pl.measure_stops(_stop_race(n=17), first_seen_at=T0)
        self.assertEqual(m.status, "no_post_reference")

    def test_penalty_and_traffic_from_ticks(self) -> None:
        ticks = [pl.PitTick(0.0, 0, 5, 4, 400), pl.PitTick(1.0, 1, 5, 4, 0), pl.PitTick(5.0, 2, 5, 4, 0),
                 pl.PitTick(8.0, 1, 0, 6, 0), pl.PitTick(20.0, 0, 0, 6, 300)]
        (m,) = pl.measure_stops(_stop_race(), first_seen_at=T0, ticks_for=lambda *a: ticks)
        self.assertEqual(m.status, "penalty_served")
        self.assertIn("traffic", m.flags)
        self.assertAlmostEqual(m.pit_lane_s, 7.0)
        self.assertEqual(m.positions_lost, 2)


class ProfileTests(unittest.TestCase):
    STOPS = [
        _stop(1, "A", 20.0, 1), _stop(1, "A", 21.0, 1),
        _stop(2, "B", 24.0, 2), _stop(2, "B", 25.0, 2),
        _stop(3, "C", 18.0, 3),
        _stop(4, "D", 22.0, 4), _stop(4, "D", 23.5, 4),
    ]

    def test_profile_never_sees_the_session_itself_or_later_ones(self) -> None:
        p = pl.profile_as_of(self.STOPS, as_of=T0 + timedelta(days=2))
        self.assertEqual(set(p["tracks"]), {"A"})
        self.assertEqual(p["n_sessions"], 1)

    def test_single_stop_is_pulled_towards_the_mean(self) -> None:
        p = pl.profile_as_of(self.STOPS)
        c = p["tracks"]["C"]
        mu = p["pooling"]["mu_ms"]
        self.assertEqual(c["reliability"], "low")
        self.assertGreater(c["pit_loss_ms"], 18000.0)
        self.assertLess(c["pit_loss_ms"], mu)
        self.assertEqual(p["tracks"]["A"]["reliability"], "medium")
        self.assertGreater(c["shrinkage_to_mean"], p["tracks"]["A"]["shrinkage_to_mean"])

    def test_unseen_track_uses_f1_26_mean_and_no_data_uses_fixed_default(self) -> None:
        p = pl.profile_as_of(self.STOPS)
        fb = pl.pit_loss_for(p, "Nowhere")
        self.assertEqual(fb["reliability"], "fallback")
        self.assertAlmostEqual(fb["pit_loss_ms"], p["pooling"]["mu_ms"])
        d = pl.pit_loss_for(None, "A")
        self.assertEqual((d["pit_loss_ms"], d["source"]), (pl.FALLBACK_PIT_LOSS_MS, "fixed_default"))
        empty = pl.pit_loss_for(pl.profile_as_of(self.STOPS, as_of=T0), "A")
        self.assertEqual(empty["source"], "fixed_default")

    def test_chronological_evaluation_uses_only_earlier_races(self) -> None:
        sessions = [
            pl.SessionInfo(u, t, T0 + timedelta(days=d), 2026, 15, "db")
            for u, t, d in ((1, "A", 1), (2, "B", 2), (3, "C", 3), (4, "D", 4))
        ]
        ev = pl.evaluate_chronological(self.STOPS, sessions)
        first = [r for r in ev["rows"] if r["session_uid"] == "1"]
        self.assertTrue(all(r["pred_ms"] == pl.FALLBACK_PIT_LOSS_MS for r in first))
        third = [r for r in ev["rows"] if r["session_uid"] == "3"][0]
        self.assertAlmostEqual(third["pred_ms"], pl.profile_as_of(self.STOPS[:4])["pooling"]["mu_ms"])


class PromotionTests(unittest.TestCase):
    def test_failed_candidate_is_not_promoted_and_rollback_restores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pl, "models_dir", return_value=Path(tmp)):
            for name, passed in (("v1", True), ("v2", True), ("v3", False)):
                (Path(tmp) / name).mkdir()
                (Path(tmp) / name / "manifest.json").write_text(
                    json.dumps({"validation": {"passed": passed, "checks": {}}}), encoding="utf-8"
                )
            pl.promote("v1")
            pl.promote("v2")
            with self.assertRaises(SystemExit):
                pl.promote("v3")
            self.assertEqual(pl.read_active()["active"], "v2")
            self.assertEqual(pl.rollback(), "v1")
            self.assertIsNone(pl.rollback())
            self.assertIsNone(pl.load_active_stops())


class SimulatorInputTests(unittest.TestCase):
    def test_default_is_the_phase5_fixed_pit_loss(self) -> None:
        test = _race(9, "Z", slope_ms=150.0)
        prior = _prior(150.0)
        a = simulate(test[10], test, prior, total_laps=TOTAL)
        b = simulate(test[10], test, prior, total_laps=TOTAL, pit_loss=pl.pit_loss_for(None, "Z"))
        self.assertEqual(a["best"], b["best"])
        self.assertEqual(a["pit_loss"]["source"], "fixed_default")

    def test_cheaper_stops_mean_at_least_as_many_stops(self) -> None:
        test = _race(9, "Z", slope_ms=150.0)
        prior = _prior(150.0)
        cheap = simulate(test[5], test, prior, total_laps=TOTAL, pit_loss={"pit_loss_ms": 5000.0, "source": "t"})
        dear = simulate(test[5], test, prior, total_laps=TOTAL, pit_loss={"pit_loss_ms": 60000.0, "source": "t"})
        self.assertGreater(cheap["best"]["n_stops"], dear["best"]["n_stops"])
        self.assertAlmostEqual(dear["best"]["components"]["pit_ms"], 60000.0 * dear["best"]["n_stops"])


if __name__ == "__main__":
    unittest.main()
