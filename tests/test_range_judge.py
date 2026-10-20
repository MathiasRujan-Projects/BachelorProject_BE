"""Range-based counterfactual judge: evidence support, scenarios, verdicts, fair comparisons."""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry import range_judge as rj  # noqa: E402
from telemetry.race_state import LapSnapshot, race_start_rule  # noqa: E402
from telemetry.strategy_model import FUEL_EFFECT_MS_PER_KG, build_state, fit_prior  # noqa: E402
from telemetry.strategy_sim import Damage, new_stint_model  # noqa: E402

BURN_KG = 1.5


def _race(uid: int, stints: list[tuple[int, int, float]], wear_rate: float = 1.73) -> list[LapSnapshot]:
    """``stints`` = (laps incl. in-lap, compound, fuel-corrected slope ms/lap); 80 s + slope * age."""
    laps: list[LapSnapshot] = []
    n = 0
    for k, (length, code, slope) in enumerate(stints):
        for age in range(length):
            n += 1
            last = age == length - 1 and k < len(stints) - 1
            fuel_start = 100.0 - BURN_KG * (n - 1)
            t = 80_000.0 + FUEL_EFFECT_MS_PER_KG * (fuel_start - BURN_KG / 2) + slope * age
            laps.append(
                LapSnapshot(
                    session_uid=uid, vehicle_idx=21, lap_number=n, track="T", lap_time_ms=int(round(t)),
                    is_outlap=age == 0 and k > 0, is_inlap=last, compound_at_start=code, tyre_age_at_start=age,
                    fuel_at_start_kg=fuel_start, fuel_at_end_kg=fuel_start - BURN_KG, fuel_consumed_kg=BURN_KG,
                    stint_id=k + 1, lap_in_stint=age + 1, wear_avg_start=wear_rate * age,
                    wear_avg_end=wear_rate * (age + 1), wear_delta_avg=wear_rate, pit_this_lap=last,
                    track_temperature=35, standing_start=n == 1,
                )
            )
    return laps


MONZA = [(16, 17, 0.0), (27, 17, 129.0), (10, 16, 250.0)]  # in-laps 16 and 43, 53 laps


class _Fp:
    def g(self, s: float) -> float:
        return -500.0 * s


class _Ns:
    def base_ms(self, s: float) -> float:
        return 20.0 * math.exp(0.5 * s)


def _setup(L: int = 10):
    prior = fit_prior(sum((_race(u, [(20, 18, 80.0), (20, 17, 100.0), (13, 16, 150.0)]) for u in (2, 3, 4, 5)), []))
    hist = _race(1, MONZA)
    with race_start_rule(rj.JUDGE_RULE):
        ev = rj.stint_evidence(hist, 1, 16)
        state = build_state(hist[L - 1], hist[:L], prior)
    return prior, hist, ev, state


class SupportTests(unittest.TestCase):
    max_age = {"17": 25, "16": 9}

    def test_plan_within_evidence(self) -> None:
        self.assertTrue(rj.plan_supported([[16, 17], [43, 16]], 16, 53, self.max_age))
        self.assertTrue(rj.plan_supported([[19, 17], [43, 16]], 16, 53, self.max_age))

    def test_current_set_beyond_observed_age(self) -> None:
        self.assertFalse(rj.plan_supported([[20, 17], [43, 16]], 16, 53, self.max_age))
        self.assertFalse(rj.plan_supported([], 16, 53, self.max_age))

    def test_stint_identical_to_the_drivers_cancels_and_is_accepted(self) -> None:
        # Monza F1 26: the final C5 stint started under the safety car and has no pace fit.
        max_age = {"17": 25}
        driver = [(16, 17), (43, 16)]
        self.assertFalse(rj.plan_supported([[16, 17], [43, 16]], 16, 53, max_age))
        self.assertTrue(rj.plan_supported([[16, 17], [43, 16]], 16, 53, max_age, driver))
        self.assertTrue(rj.plan_supported([[18, 17], [43, 16]], 16, 53, max_age, driver))
        self.assertFalse(rj.plan_supported([[16, 17], [40, 16]], 16, 53, max_age, driver))  # C5 from lap 40: not run

    def test_unobserved_compound_and_new_set_too_old(self) -> None:
        self.assertFalse(rj.plan_supported([[16, 18]], 16, 53, self.max_age))
        self.assertEqual(rj.plan_unobserved_compounds([[16, 18], [40, 16]], self.max_age), [18])
        self.assertFalse(rj.plan_supported([[16, 17]], 16, 53, self.max_age))  # 37 laps on a set seen to age 25


class ObservedFitTests(unittest.TestCase):
    def test_noise_free_fit_recovers_slope_with_zero_se(self) -> None:
        hist = _race(1, MONZA)
        with race_start_rule(rj.JUDGE_RULE):
            f = rj.observed_fit(hist, 2)
        assert f is not None
        self.assertAlmostEqual(f["slope_ms"], 129.0, delta=0.5)
        self.assertLess(f["se_slope_ms"], 1.0)
        self.assertEqual(f["compound"], 17)

    def test_evidence_lists_later_compounds_and_ages(self) -> None:
        _p, _h, ev, _s = _setup()
        self.assertEqual(sorted(ev["later"]), ["16", "17"])
        self.assertEqual(ev["max_age"]["17"], 25)


class ScenarioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.prior, _h, self.ev, self.state = _setup()
        self.wear = {c: new_stint_model(self.state, self.prior, c).wear_rate_pct for c in (16, 17, 18)}

    def _models(self, sc: rj.Scenario):
        return rj.scenario_models(sc, self.ev, self.state, (16, 17, 18), 17, self.prior, self.wear, _Fp(), _Ns())

    def test_statistical_bounds_move_in_the_early_stop_direction(self) -> None:
        s0, m0 = self._models(rj.Scenario("c"))
        se, me = self._models(rj.Scenario("e", stat=1))
        self.assertGreaterEqual(se.slope_ms_per_lap, s0.slope_ms_per_lap)
        self.assertLessEqual(me[17].slope_ms, m0[17].slope_ms)

    def test_slope_bounds_keep_the_observed_pace_at_the_mean_age(self) -> None:
        ev = {**self.ev, "later": {k: {**f, "se_slope_ms": 20.0} for k, f in self.ev["later"].items()}}
        mean_age = ev["later"]["17"]["mean_age"]
        out = []
        for stat in (-1, 0, 1):
            _s, m = rj.scenario_models(rj.Scenario("x", stat=stat), ev, self.state, (16, 17, 18), 17, self.prior, self.wear, _Fp(), _Ns())
            out.append((m[17].fresh_ms + m[17].slope_ms * mean_age, m[17].slope_ms))
        self.assertAlmostEqual(out[0][0], out[1][0], places=6)
        self.assertAlmostEqual(out[2][0], out[1][0], places=6)
        self.assertAlmostEqual(out[2][1] - out[1][1], -rj.Z90 / math.sqrt(2) * 20.0, places=6)

    def test_observed_compounds_ignore_the_model_family(self) -> None:
        _s, v2 = self._models(rj.Scenario("v", family="v2"))
        _s, learned = self._models(rj.Scenario("l", family="learned"))
        self.assertEqual(v2[16], learned[16])  # C5 was run later in the race
        self.assertNotEqual(v2[18].fresh_ms, learned[18].fresh_ms)  # C3 was not

    def test_central_prices_unobserved_compounds_at_the_family_midpoint(self) -> None:
        _s, mid = self._models(rj.Scenario("m"))
        _s, v2 = self._models(rj.Scenario("v", family="v2"))
        _s, learned = self._models(rj.Scenario("l", family="learned"))
        self.assertAlmostEqual(mid[18].fresh_ms, 0.5 * (v2[18].fresh_ms + learned[18].fresh_ms), places=6)
        self.assertAlmostEqual(mid[18].slope_ms, 0.5 * (v2[18].slope_ms + learned[18].slope_ms), places=6)


class MonzaEvaluatorRegressionTests(unittest.TestCase):
    """Monza F1 26: a flat current set, extrapolated to the wear cliff, made 'stay out to lap 40' the
    judge's best plan though the set was only ever driven to lap 16."""

    def test_model_best_beyond_evidence_is_not_used_by_the_evidence_curve(self) -> None:
        prior, _h, ev, state = _setup()
        cands = (16, 17, 18)
        kwargs = {"total_laps": 53, "current_compound": 17, "used_compounds": {17}, "compounds": list(cands), "damage": Damage()}
        out = rj.judge_curves(
            evidence_by_rule={rj.JUDGE_RULE: ev}, state_by_rule={rj.JUDGE_RULE: state}, prior_by_rule={rj.JUDGE_RULE: prior},
            cands=cands, to_code=17, engineer_wear={c: new_stint_model(state, prior, c).wear_rate_pct for c in cands},
            fam_fp=_Fp(), fam_ns=_Ns(), plan_kwargs=kwargs, pit_loss_ms=20_000.0, pit_loss_sd_ms=1_000.0, in_lap=16,
        )
        model, evidence = out["R:central"], out["S:central"]
        best_model = min(model, key=model.get)
        self.assertTrue(best_model == "none" or int(best_model) > 16 + rj.EXTRAPOLATION_TOL_LAPS)
        self.assertTrue(evidence)
        self.assertTrue(all(k != "none" and int(k) <= 16 + rj.EXTRAPOLATION_TOL_LAPS for k in evidence))
        self.assertEqual({f"R:{s.name}" for s in rj.SCENARIOS} - set(out), set())
        self.assertEqual(out["scenario_fallbacks"], ["start_two_laps"])
        self.assertLess(out["R:pit_low"][best_model], out["R:pit_high"][best_model])


class VerdictAndComparisonTests(unittest.TestCase):
    def test_verdicts(self) -> None:
        self.assertEqual(rj.verdict([4.0, 9.0], [4.0, 30.0]), "bad")
        self.assertEqual(rj.verdict([0.0, 2.0], [0.0, 2.5]), "fine")
        self.assertEqual(rj.verdict([1.0, 6.0], [1.0, 6.0]), "uncertain")
        # Bahrain in-lap 37: the supported curve needs an extra stop, the model does not.
        self.assertEqual(rj.verdict([5.0, 9.1], [0.2, 4.3]), "uncertain")
        self.assertEqual(rj.verdict([0.0, 2.0], [0.0, 55.0]), "uncertain")
        self.assertEqual(rj.verdict(None, [5.0, 12.0]), "bad_model_only")
        self.assertEqual(rj.verdict(None, [0.0, 12.0]), "not_established")

    @staticmethod
    def _policy(regrets: list[dict[str, float]]) -> dict:
        return {"per_stint": [
            {"session_uid": str(i), "regret_by_scenario_s": r, "regret_evidence_s": None} for i, r in enumerate(regrets)
        ]}

    def test_no_ranking_when_scenarios_disagree(self) -> None:
        judges = ["R:a", "R:b"]
        live = self._policy([{"a": 0.0, "b": 10.0}, {"a": 5.0, "b": 0.0}])
        cand = self._policy([{"a": 4.0, "b": 0.0}, {"a": 6.0, "b": 2.0}])
        c = rj.compare(live, cand, judges)
        self.assertEqual(c["ranking"], "not established (scenarios disagree)")
        self.assertEqual(c["total_diff_range_s"], [-8.0, 5.0])
        self.assertEqual(c["stints_mixed_or_small"], 2)

    def test_ranking_only_when_every_scenario_agrees(self) -> None:
        judges = ["R:a", "R:b"]
        live = self._policy([{"a": 10.0, "b": 12.0}])
        cand = self._policy([{"a": 1.0, "b": 2.0}])
        c = rj.compare(live, cand, judges)
        self.assertEqual(c["ranking"], "b better in every scenario")
        self.assertEqual(c["stints_better_by_material_margin_in_every_scenario"], 1)


class MergeTests(unittest.TestCase):
    @staticmethod
    def _replay(judge_cost: float, laps: tuple[int, ...] = (5, 6)) -> dict:
        return {"races": [{
            "session_uid": "1", "track": "T", "total_laps": 50, "race_index": 1,
            "stints": [{
                "in_lap": 20, "compound_from": 17, "compound_to": 18, "driver_stops": [20],
                "evidence": {"current": {}, "later": {}, "max_age": {}},
                "laps": [{"lap": L, "tyre_age": L, rj.CENTRAL: {"21": judge_cost}, "S:central": {"21": judge_cost},
                          "base": {"21": 1.0}} for L in laps],
            }],
        }]}

    def test_decision_laps_are_intersected_and_engineers_prefixed(self) -> None:
        races = rj.merge_replays({"off": self._replay(5.0), "fix": self._replay(5.0, laps=(6,))})
        laps = races[0]["stints"][0]["laps"]
        self.assertEqual([x["lap"] for x in laps], [6])
        self.assertIn("off:base", laps[0])
        self.assertIn("fix:base", laps[0])

    def test_judge_must_be_identical_across_replays(self) -> None:
        with self.assertRaises(ValueError):
            rj.merge_replays({"off": self._replay(5.0), "fix": self._replay(6.0)})


if __name__ == "__main__":
    unittest.main()
