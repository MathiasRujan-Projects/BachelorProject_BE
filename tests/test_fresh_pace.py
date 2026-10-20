"""PHASE 6 item 4: learned fresh-tyre pace (fp1), simulator wiring, regret-calibrated box threshold."""
from __future__ import annotations

import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.fresh_pace import FreshPaceModel, fit_fresh_pace, transition  # noqa: E402
from telemetry.pit_window_study import regret_threshold  # noqa: E402
from telemetry.strategy_sim import COMPOUND_STEP_MS, engineer_model_name, simulate  # noqa: E402
from tests.test_pit_window import _cal  # noqa: E402
from tests.test_strategy_model import _race  # noqa: E402
from tests.test_strategy_sim import TOTAL, _prior  # noqa: E402

PAIRS = ((3, 4), (4, 3), (3, 3), (2, 3), (4, 2), (3, 5), (5, 4), (4, 4))


def _t(uid: int, s_cur: float, s_new: float, gain: float, ref: float = 80_000.0) -> dict:
    """Transition whose new set is ``gain`` ms faster than the current stint's age-0 intercept ``ref``."""
    return {
        "session_uid": str(uid), "race_index": uid, "track": f"T{uid}", "in_lap": 20,
        "s_cur": float(s_cur), "s_new": float(s_new), "laps_on_set": 20.0,
        "fresh_same_ms": ref + 50.0, "fresh_ols_ms": ref, "fresh_obs_ms": ref - gain,
    }


def _rows(gain_fn, n_races: int = 6) -> list[dict]:
    return [_t(i, a, b, gain_fn(a, b)) for i in range(n_races) for a, b in PAIRS[i % 4: i % 4 + 3]]


def _model(**kw) -> FreshPaceModel:
    base = dict(
        reference="ols", estimator="huber", offset_ms=500.0, step_ms=300.0, deviation_ms={},
        soft_range=[1.0, 5.0], n_transitions=10, n_races=5, offset_source="learned", step_source="learned",
        pooling_lambda=None, use_learned=True,
    )
    return FreshPaceModel(**{**base, **kw})


class TransitionTests(unittest.TestCase):
    def test_reference_and_observed_pace(self) -> None:
        row = {
            "session_uid": "1", "race_index": 3, "track": "X", "in_lap": 20, "code_cur": 18, "code_new": 17,
            "baseline": {"fresh_ms": 79_700.0}, "state": {"tyre_age": 18}, "truth": {"intercept_ms": 79_500.0},
            "current": {"intercept_ms": 79_900.0},
        }
        t = transition(row)
        self.assertEqual(t["fresh_same_ms"], 79_700.0 + COMPOUND_STEP_MS)  # C3 -> C4: one step softer
        self.assertEqual(t["fresh_ols_ms"], 79_900.0)
        self.assertEqual(t["laps_on_set"], 19.0)


class FitTests(unittest.TestCase):
    def test_recovers_offset_and_step(self) -> None:
        m = fit_fresh_pace(_rows(lambda a, b: 200 + 150 * (b - a)), estimator="ls", pooled=False, gate=False)
        self.assertAlmostEqual(m.offset_ms, 200.0, delta=1.0)
        self.assertAlmostEqual(m.step_ms, 150.0, delta=1.0)
        self.assertAlmostEqual(m.gain_ms(3, 4), 350.0, delta=1.0)

    def test_huber_resists_one_bad_transition(self) -> None:
        rows = _rows(lambda a, b: 200 + 150 * (b - a))
        rows[0] = _t(0, rows[0]["s_cur"], rows[0]["s_new"], 4000.0)
        ls = fit_fresh_pace(rows, estimator="ls", pooled=False, gate=False)
        hub = fit_fresh_pace(rows, estimator="huber", pooled=False, gate=False)
        self.assertLess(abs(hub.offset_ms - 200.0), abs(ls.offset_ms - 200.0))
        self.assertLess(abs(hub.offset_ms - 200.0), 60.0)

    def test_too_few_races_keeps_the_assumption(self) -> None:
        m = fit_fresh_pace(_rows(lambda a, b: 200 + 150 * (b - a), n_races=2))
        self.assertFalse(m.use_learned)
        self.assertEqual(m.step_ms, COMPOUND_STEP_MS)
        self.assertTrue(m.step_source.startswith("assumed"))

    def test_gate_keeps_assumed_step_when_learning_does_not_help(self) -> None:
        m = fit_fresh_pace(_rows(lambda a, b: COMPOUND_STEP_MS * (b - a)))
        self.assertFalse(m.use_learned)
        fresh, label = m.fresh(80_100.0, 80_000.0, 3.0, 4.0)
        self.assertAlmostEqual(fresh, 80_000.0 - COMPOUND_STEP_MS)
        self.assertIn("assumed 300", label)

    def test_no_extrapolation_beyond_trained_softness(self) -> None:
        m = _model(offset_ms=0.0, step_ms=150.0, soft_range=[2.0, 4.0])
        self.assertAlmostEqual(m.gain_ms(3, 4), 150.0)
        self.assertAlmostEqual(m.gain_ms(4, 5), COMPOUND_STEP_MS)

    def test_phase5_v2_until_the_current_stint_has_a_fit(self) -> None:
        fresh, label = _model().fresh(80_100.0, None, 3.0, 4.0)
        self.assertAlmostEqual(fresh, 80_100.0 - COMPOUND_STEP_MS)
        self.assertTrue(label.startswith("phase5_v2"))


class SimulatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.race = _race(9, "Z", slope_ms=40.0)
        self.prior = _prior(40.0)

    def test_fresh_pace_changes_the_plan_and_is_labelled(self) -> None:
        v2 = simulate(self.race[14], self.race, self.prior, total_laps=TOTAL)
        fp = simulate(self.race[14], self.race, self.prior, total_laps=TOTAL, fresh_pace=_model())
        self.assertEqual(v2["fresh_pace_model"], "phase5_v2")
        self.assertEqual(fp["fresh_pace_model"], "fp1 learned")
        self.assertLess(fp["best"]["total_ms"], v2["best"]["total_ms"])  # every new set 0.5 s faster
        json.dumps(fp)

    def test_future_laps_do_not_change_the_plan(self) -> None:
        mutated = self.race[:15] + [replace(s, lap_time_ms=s.lap_time_ms + 4000) for s in self.race[15:]]
        a = simulate(self.race[14], self.race, self.prior, total_laps=TOTAL, fresh_pace=_model())
        b = simulate(self.race[14], mutated, self.prior, total_laps=TOTAL, fresh_pace=_model())
        self.assertEqual(a["best"], b["best"])

    def test_engineer_model_name_matches_the_calibration_keys(self) -> None:
        self.assertEqual(engineer_model_name(None, None), "phase5_v2")
        self.assertEqual(engineer_model_name(None, _model(use_learned=False)), "phase5_v2+fp1")
        self.assertEqual(engineer_model_name(None, _model()), "phase5_v2+fp1_learned")


def _regret_race() -> dict:
    """Engineer: stopping now looks cheaper by 100 ms per lap of tyre age past lap 10 (never urgent);
    judge: the right stop is lap 20, 400 ms per lap away from it, no-stop very expensive."""
    laps = []
    for L in range(10, 20):
        opts = list(range(L + 1, 26))
        d = 100.0 * (L - 10)
        laps.append({
            "lap": L,
            "tyre_age": L - 5,
            "base": {**{str(p): (0.0 if p == L + 1 else d) for p in opts}, "none": d + 1},
            "judge": {**{str(p): 400.0 * abs(p - 20) for p in opts}, "none": 50_000.0},
        })
    return {"session_uid": "1", "race_index": 0, "track": "T", "total_laps": 30,
            "stints": [{"in_lap": 20, "laps": laps}]}


class RegretThresholdTests(unittest.TestCase):
    def test_threshold_minimises_whole_stint_regret(self) -> None:
        with mock.patch("telemetry.pit_window_study.calibrate", return_value=_cal(1.0)):
            cal = regret_threshold([_regret_race()])
        # deciles of the predicted delay costs 100..900 ms; only > 800 ms waits until lap 20
        self.assertAlmostEqual(cal.box_threshold_ms, 820.0)

    def test_no_evidence_means_no_threshold(self) -> None:
        with mock.patch("telemetry.pit_window_study.calibrate", return_value=_cal(None)):
            self.assertIsNone(regret_threshold([_regret_race()]))


if __name__ == "__main__":
    unittest.main()
