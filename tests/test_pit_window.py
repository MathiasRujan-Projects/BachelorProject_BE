"""PHASE 6 uncertainty-aware pit windows: cost curve, calibration, the call, wording, simulator wiring."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.pit_window import (  # noqa: E402
    DEFAULT_BOX_VS_STAY_MARGIN_MS,
    MIN_BUCKET_SAMPLES,
    NO_STOP,
    Calibration,
    box_threshold,
    callout,
    cost_curve,
    decide,
    fit_calibration,
    isotonic,
    load_active,
    load_for_model,
)
from telemetry.pit_window_study import _continue  # noqa: E402
from telemetry.strategy_sim import Damage, Plan, brief_strategy, simulate  # noqa: E402
from tests.test_strategy_sim import TOTAL, _prior  # noqa: E402
from tests.test_strategy_model import _race  # noqa: E402


def _cal(threshold_ms: float | None, u_ms: float = 0.0) -> Calibration:
    return Calibration(u_ms=[u_ms] * 8, n=[100] * 8, box_threshold_ms=threshold_ms)


def _plan(stops, total_ms) -> Plan:
    return Plan(stops=stops, total_ms=total_ms, laps_ms=total_ms, pit_ms=0.0, damage_ms=0.0, cliff_ms=0.0,
                stint_wear_end=[], repair_front_wing=False, flags=[])


class CurveTests(unittest.TestCase):
    def test_best_plan_per_first_stop_lap(self) -> None:
        plans = [
            _plan([(12, 18)], 105.0),
            _plan([(12, 17), (30, 18)], 101.0),
            _plan([(14, 18)], 103.0),
            _plan([], 120.0),
        ]
        self.assertEqual(cost_curve(plans), {12: 101.0, 14: 103.0, NO_STOP: 120.0})


class CalibrationTests(unittest.TestCase):
    def test_isotonic_is_monotone(self) -> None:
        xs, fit = isotonic([3, 1, 2, 4], [1.0, 2.0, 0.0, 5.0])
        self.assertEqual(list(xs), [1, 2, 3, 4])
        self.assertTrue(all(a <= b for a, b in zip(fit, fit[1:])))
        self.assertAlmostEqual(float(fit[0]), 1.0)  # 2 and 0 pooled

    def test_threshold_is_where_observed_cost_turns_positive(self) -> None:
        pred = [-2000, -1000, 500, 1000, 1500, 2000]
        obs = [-3000, -1000, -1000, -500, 1000, 2000]
        self.assertAlmostEqual(box_threshold(pred, obs), 1250.0)

    def test_no_threshold_without_evidence(self) -> None:
        self.assertIsNone(box_threshold([1.0, 2.0], [-1.0, -2.0]))
        few = [(float(i), float(i)) for i in range(1, MIN_BUCKET_SAMPLES)]
        self.assertIsNone(fit_calibration([], few).box_threshold_ms)

    def test_window_band_is_median_abs_error_and_monotone(self) -> None:
        errs = [(1, e) for e in [-300.0, 100.0, 200.0] * 10] + [(2, e) for e in [50.0, -50.0] * 15]
        pairs = [(float(i), float(i) - 5.0) for i in range(1, 30)]
        cal = fit_calibration(errs, pairs, ["a"])
        self.assertAlmostEqual(cal.u(1), 200.0)
        self.assertAlmostEqual(cal.u(2), 200.0)  # median 50 lifted to keep U non-decreasing
        self.assertAlmostEqual(cal.u(30), 200.0)  # empty buckets borrow the nearest smaller one
        self.assertAlmostEqual(cal.box_threshold_ms, 5.5)
        again = Calibration.from_json(json.loads(json.dumps(cal.to_json())))
        self.assertEqual(again.box_threshold_ms, cal.box_threshold_ms)

    def test_load_active_needs_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "v1").mkdir()
            (d / "v1" / "calibration.json").write_text(json.dumps(_cal(800.0).to_json()), encoding="utf-8")
            self.assertIsNone(load_active(d))
            (d / "active.json").write_text(json.dumps({"active": "v1"}), encoding="utf-8")
            cal = load_active(d)
            self.assertEqual(cal.version, "v1")
            self.assertEqual(cal.box_threshold_ms, 800.0)

    def test_load_for_model_never_uses_a_mismatched_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "v1").mkdir()
            (d / "ns1").mkdir()
            v1 = _cal(800.0)
            v1.engineer_model = "phase5_v2"
            ns = _cal(400.0)
            ns.engineer_model = "ns1"
            (d / "v1" / "calibration.json").write_text(json.dumps(v1.to_json()), encoding="utf-8")
            (d / "ns1" / "calibration.json").write_text(json.dumps(ns.to_json()), encoding="utf-8")
            (d / "active.json").write_text(json.dumps({"active": "v1"}), encoding="utf-8")
            matched = load_for_model("phase5_v2", d)
            self.assertEqual(matched.version, "v1")
            other = load_for_model("ns1", d)
            self.assertEqual(other.version, "ns1")
            self.assertEqual(other.box_threshold_ms, 400.0)
            self.assertIsNone(load_for_model("ns1+fp1", d))


class DecideTests(unittest.TestCase):
    QUAD = {p: 100.0 * (p - 15) ** 2 for p in range(10, 21)}

    def test_uncalibrated_boxes_when_cheapest(self) -> None:
        d = decide(dict(self.QUAD), 14, 30, None)
        self.assertEqual(d["call"], "BOX")
        self.assertFalse(d["calibrated"])
        self.assertEqual(decide(dict(self.QUAD), 13, 30, None)["call"], "STAY_OUT")

    def test_calibrated_waits_while_delay_is_cheap(self) -> None:
        cal = _cal(250.0)
        self.assertEqual(decide(dict(self.QUAD), 14, 30, cal)["call"], "STAY_OUT")  # waiting costs 100 ms
        curve = {p: c for p, c in self.QUAD.items() if p >= 17}
        d = decide(curve, 16, 30, cal)  # now = 17, waiting costs 500 ms
        self.assertEqual((d["call"], d["reason"]), ("BOX", "window_closing"))
        self.assertAlmostEqual(d["delay_cost_ms"], 500.0)

    def test_compares_every_later_lap_not_just_the_next(self) -> None:
        curve = {11: 100.0, 12: 1500.0, 20: 50.0}
        d = decide(curve, 10, 30, None)
        self.assertEqual(d["call"], "STAY_OUT")
        self.assertEqual(d["best_delay_option"], 20)

    def test_no_stop_counts_as_a_later_option(self) -> None:
        d = decide({11: 100.0, 12: 900.0, NO_STOP: 80.0}, 10, 30, _cal(0.0))
        self.assertEqual(d["call"], "STAY_OUT")
        self.assertEqual(d["best_delay_option"], NO_STOP)
        self.assertFalse(d["mandatory_stop"])

    def test_mandatory_stop_on_the_last_feasible_lap(self) -> None:
        d = decide({27: 5000.0}, 26, 30, _cal(1e9))
        self.assertEqual((d["call"], d["reason"]), ("BOX", "mandatory"))
        self.assertTrue(d["mandatory_stop"])
        self.assertEqual(callout(d), "Box, box. Last lap for the mandatory stop.")

    def test_window_and_target(self) -> None:
        d = decide(dict(self.QUAD), 9, 30, _cal(1e9, u_ms=450.0))
        self.assertEqual(d["target_lap"], 15)
        self.assertEqual((d["window"]["first_lap"], d["window"]["last_lap"]), (13, 17))
        self.assertEqual(callout(d), "Pit window laps 13-17. Box on lap 15. Stay out.")
        closing = decide({p: c for p, c in self.QUAD.items() if p >= 18}, 17, 30, _cal(250.0, u_ms=450.0))
        self.assertEqual(callout(closing), "Box, box. Pit window closing.")

    def test_no_stop_best(self) -> None:
        d = decide({11: 500.0, NO_STOP: 0.0}, 10, 30, _cal(0.0))
        self.assertEqual(callout(d), "No stop needed. Stay out.")

    def test_box_now_vs_stay_flips_inside_window(self) -> None:
        curve = {18: 100.0, 19: 105.0, 20: 110.0}
        stay = decide(curve, 17, 30, _cal(1e9, u_ms=500.0), box_now_vs_stay_ms=800.0)
        self.assertEqual(stay["call"], "STAY_OUT")
        box = decide(curve, 17, 30, _cal(1e9, u_ms=500.0), box_now_vs_stay_ms=-700.0)
        self.assertEqual(box["call"], "BOX")
        self.assertEqual(box["reason"], "box_now_cheaper")
        self.assertEqual(callout(box), "Box this lap. Stopping now is cheaper by 0.7 s.")

    def test_hysteresis_holds_box_while_staying_out_still_costs(self) -> None:
        curve = {15: 50.0, 16: 200.0, 20: 180.0}
        first = decide(curve, 14, 30, _cal(40.0))
        self.assertEqual(first["call"], "BOX")
        jitter = {15: 50.0, 16: 80.0, 20: 70.0}  # delay cost 20 ms, below threshold
        held = decide(jitter, 14, 30, _cal(40.0), previous_call="BOX")
        self.assertEqual(held["call"], "BOX")
        dropped = decide(jitter, 14, 30, _cal(40.0), previous_call="STAY_OUT")
        self.assertEqual(dropped["call"], "STAY_OUT")
        cheap = {15: 100.0, 16: 50.0, 20: 40.0}  # staying out is cheaper
        self.assertEqual(decide(cheap, 14, 30, _cal(40.0), previous_call="BOX")["call"], "STAY_OUT")


class ContinuationTests(unittest.TestCase):
    def test_policy_that_did_not_box_keeps_deciding_on_the_last_curve(self) -> None:
        last = {"lap": 19, "base": {str(p): 100.0 * (p - 25) ** 2 for p in range(20, 31)}, "judge": {}}
        self.assertEqual(_continue(last, 40, None), 25)
        self.assertEqual(_continue(last, 40, _cal(150.0)), 26)

    def test_continuation_ends_at_no_stop(self) -> None:
        last = {"lap": 19, "base": {"20": 900.0, NO_STOP: 0.0}, "judge": {}}
        self.assertEqual(_continue(last, 40, _cal(0.0)), NO_STOP)


class SimulatorWiringTests(unittest.TestCase):
    def test_uncalibrated_call_equals_cheapest_plan(self) -> None:
        test = _race(9, "Z", slope_ms=40.0)
        prior = _prior(40.0)
        margin = DEFAULT_BOX_VS_STAY_MARGIN_MS
        for lap in (5, 9, 14, 20):
            for dmg in (None, Damage(front_wing_pct=50.0)):
                r = simulate(test[lap], test, prior, total_laps=TOTAL, damage=dmg)
                box_vs = r.get("box_now_vs_stay_ms")
                window = (r.get("pit_window") or {}).get("window")
                now = int(r["lap_number"]) + 1
                in_window = (
                    isinstance(window, dict)
                    and window.get("first_lap") is not None
                    and int(window["first_lap"]) <= now <= int(window["last_lap"])
                )
                if in_window and box_vs is not None:
                    if box_vs < -margin:
                        self.assertTrue(r["box_this_lap"])
                    elif box_vs > margin:
                        self.assertFalse(r["box_this_lap"])
                elif not in_window:
                    if r["pit_window"].get("reason") == "early_stint":
                        self.assertFalse(r["box_this_lap"])
                    else:
                        self.assertEqual(r["box_this_lap"], r["cheapest_is_box_now"])
                self.assertEqual(r["inputs"]["box_threshold"], "assumption")

    def test_calibrated_threshold_decides_broken_wing_call(self) -> None:
        test = _race(9, "Z", slope_ms=40.0)
        prior = _prior(40.0)
        dmg = Damage(front_wing_pct=50.0)
        base = simulate(test[9], test, prior, total_laps=TOTAL, damage=dmg)
        cost = base["pit_window"]["delay_cost_ms"]
        self.assertGreater(cost, 0)
        below = simulate(test[9], test, prior, total_laps=TOTAL, damage=dmg, window_calibration=_cal(cost - 1.0))
        above = simulate(test[9], test, prior, total_laps=TOTAL, damage=dmg, window_calibration=_cal(cost + 1.0))
        box_vs_below = below.get("box_now_vs_stay_ms")
        if box_vs_below is not None and box_vs_below > DEFAULT_BOX_VS_STAY_MARGIN_MS:
            self.assertFalse(below["box_this_lap"])
        else:
            self.assertTrue(below["box_this_lap"])
        box_vs = above.get("box_now_vs_stay_ms")
        if box_vs is not None and box_vs < -DEFAULT_BOX_VS_STAY_MARGIN_MS:
            self.assertTrue(above["box_this_lap"], "in-window box-now advantage overrides high delay threshold")
        else:
            self.assertFalse(above["box_this_lap"])
        self.assertTrue(above["cheapest_is_box_now"])
        self.assertEqual(above["inputs"]["box_threshold"], "learned")
        brief = brief_strategy(above)
        if box_vs is not None and box_vs < -DEFAULT_BOX_VS_STAY_MARGIN_MS:
            self.assertEqual(brief["call"], "BOX")
        else:
            self.assertEqual(brief["call"], "STAY_OUT")
            self.assertTrue(brief["callout"].endswith("Stay out."))
        self.assertEqual(brief["box_threshold_source"], "calibrated")
        below_brief = brief_strategy(below)
        box_vs_below = below.get("box_now_vs_stay_ms")
        if box_vs_below is not None and box_vs_below < -DEFAULT_BOX_VS_STAY_MARGIN_MS:
            self.assertEqual(below_brief["call"], "BOX")
            self.assertEqual(below_brief["callout"], "Box this lap. Stopping now is cheaper by {:.1f} s.".format(abs(box_vs_below) / 1000.0))
        else:
            self.assertEqual(below_brief["callout"], "Box, box. Pit window closing.")
        json.dumps(above)


class LiveWindowTests(unittest.TestCase):
    def _run(self, calibration):
        from telemetry.live_race_engineer import LiveOrchestrator, MemoryLapSource, MemoryProgress
        from telemetry.strategy_sim import assumed_damage_cost
        from telemetry.strategy_model import fit_prior

        race = _race(9, "Z", slope_ms=60.0)
        src = MemoryLapSource(race, session_uid=9, vehicle_idx=21, total_laps=TOTAL)
        orch = LiveOrchestrator(
            source=src, progress=MemoryProgress(), emit=False,
            strategy_prior=fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C")),
            damage_cost=assumed_damage_cost(), pit_window=calibration,
        )
        orch.progress.set(9, 21, 14)
        src.complete(15)
        return orch.tick()[0]

    def test_message_states_the_window_and_its_basis(self) -> None:
        r = self._run(None)
        self.assertIn("Pit window:            ", r.message)
        self.assertIn("uncalibrated: box when cheapest", r.message)
        self.assertIn("box threshold assumption", r.message)
        r = self._run(_cal(1e9, u_ms=500.0))
        self.assertIn("calibrated on past races", r.message)
        self.assertIn("Mandatory stop:        by lap", r.message)
        self.assertFalse(r.strategy["box_this_lap"])
        self.assertTrue(r.strategy["callout"].endswith("Stay out."))

    def test_radio_reads_the_callout(self) -> None:
        from telemetry.radio_voice import local_reply

        brief = {"action": "STAY_OUT", "strategy": {
            "available": True, "plan": "lap 33 C3", "callout": "Pit window laps 30-35. Target lap 33. Stay out."}}
        reply = local_reply("when do we box?", brief)
        self.assertIn("Pit window laps 30-35. Target lap 33. Stay out.", reply)


class CarChangeKeepsCalibrationTests(unittest.TestCase):
    """A new car index builds a new orchestrator. The loaded calibration must follow it.

    Austria logged pit-window v1 at startup and then decided every lap with the
    uncalibrated 0.0 s rule and the fixed 18 s pit loss. The strategy prior is
    passed into the constructor; the calibration and the measured pit loss were
    only written onto the first orchestrator.
    """

    def test_rebuilt_orchestrator_keeps_the_loaded_window_and_pit_loss(self) -> None:
        from unittest import mock

        from telemetry import live_race_engineer as lre

        polls = [
            {"session_uid": 99, "player_car_index": 0},
            {"session_uid": 99, "player_car_index": 21},
        ]
        window = _cal(1311.0)
        window.version = "v1"
        pit = {"pit_loss_ms": 20855.0, "source": "pit_loss_v1", "reliability": "fallback", "n_stops": 0}
        made: list = []
        real = lre.LiveOrchestrator

        def build(*args, **kwargs):
            orch = real(*args, **kwargs)
            made.append(orch)
            return orch

        with (
            mock.patch.object(lre, "fetch_live_telemetry", side_effect=polls),
            mock.patch.object(lre, "LiveOrchestrator", side_effect=build),
            mock.patch.object(lre, "load_bundle_excluding", return_value="bundle"),
            mock.patch.object(lre, "load_strategy_excluding", return_value=("prior", "cost")),
            mock.patch.object(lre, "session_pit_loss", return_value=pit),
            mock.patch.object(lre, "load_next_stint_excluding", return_value=None),
            mock.patch.object(lre, "load_fresh_pace_excluding", return_value=None),
            mock.patch.object(lre, "load_pit_window", return_value=window),
            mock.patch.object(lre.InLapPulser, "maybe_emit", return_value=None),
        ):
            lre.run_loop(
                session_uid=None,
                vehicle_idx=None,
                poll_interval=0.01,
                from_lap=None,
                once=False,
                progress=lre.MemoryProgress(),
                source_factory=lambda uid, vid: lre.MemoryLapSource(
                    [], session_uid=uid, vehicle_idx=vid, total_laps=36
                ),
                diagnose=False,
                max_polls=2,
            )

        self.assertEqual([o.source.vehicle_idx for o in made], [0, 21])
        self.assertIs(made[1].pit_window, window)
        self.assertEqual(made[1].pit_loss, pit)
        self.assertEqual(made[1].strategy_prior, "prior")
        self.assertIsNone(made[1].next_stint)
        self.assertIsNone(made[1].fresh_pace)


if __name__ == "__main__":
    unittest.main()
