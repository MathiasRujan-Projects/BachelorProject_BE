"""PHASE 6 item 3 next-stint degradation (ns1): compound curve, race factor, causality, simulator wiring."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.next_stint import (  # noqa: E402
    CompoundCurve,
    active_version,
    fit_next_stint,
    observed_current_stint,
    race_factor,
    shrink_weight,
)
from telemetry.strategy_sim import simulate  # noqa: E402
from tests.test_strategy_model import _race  # noqa: E402
from tests.test_strategy_sim import TOTAL, _prior  # noqa: E402

C2, C3, C4 = 19, 18, 17


def _slope(code: int, scale: float = 1.0) -> float:
    """Truth: 50 ms/lap on a C3, x1.5 per softness step."""
    return scale * 50.0 * 1.5 ** ({C2: 2, C3: 3, C4: 4}[code] - 3)


def _two_stints(uid: int, c1: int, c2: int, *, scale: float = 1.0, pit: int = 20, n: int = 40):
    a = _race(uid, f"T{uid}", n, slope_ms=_slope(c1, scale), compound=c1, pit_after=pit)
    b = _race(uid, f"T{uid}", n, slope_ms=_slope(c2, scale), compound=c2, pit_after=pit)
    return a[:pit] + [replace(s, compound_at_start=c2) for s in b[pit:]]


PAIRS = ((C3, C4), (C2, C3), (C4, C2), (C3, C2))


class CurveTests(unittest.TestCase):
    def test_recovers_the_compound_step_without_a_race_effect(self) -> None:
        snaps = [s for i, (a, b) in enumerate(PAIRS) for s in _two_stints(100 + i, a, b)]
        model = fit_next_stint(snaps)
        self.assertIsNotNone(model)
        self.assertAlmostEqual(model.base_ms(3.0), 50.0, delta=0.5)
        self.assertAlmostEqual(model.base_ms(4.0), 75.0, delta=0.75)
        on_curve = [{"n_laps": 30, "slope_ms": 50.0, "softness": 3.0}]
        self.assertAlmostEqual(model.race_factor(on_curve), 1.0, delta=0.01)

    def test_no_extrapolation_beyond_trained_softness(self) -> None:
        snaps = [s for i, (a, b) in enumerate(PAIRS) for s in _two_stints(100 + i, a, b)]
        model = fit_next_stint(snaps)
        self.assertEqual(model.base_ms(9.0), model.base_ms(4.0))
        self.assertEqual(model.base_ms(-3.0), model.base_ms(2.0))

    def test_race_factor_is_shrunk_by_learned_weight(self) -> None:
        races = []
        for i, scale in enumerate((0.5, 1.0, 2.0, 0.7, 1.5, 1.2)):
            noise = (0.8, 1.2) if i % 2 else (1.2, 0.8)
            races.append([
                {"softness": soft, "slope_ms": _slope(code, scale) * k, "n_laps": 15}
                for (code, soft), k in zip(((C3, 3.0), (C4, 4.0)), noise)
            ])
        curve = CompoundCurve([st for r in races for st in r])
        n0 = shrink_weight(races, curve)
        self.assertIsNotNone(n0)
        self.assertGreater(n0, 1.0)
        obs = [{"softness": 3.0, "slope_ms": 2 * curve({"softness": 3.0}), "n_laps": 20}]
        r = race_factor(obs, curve, n0)
        self.assertAlmostEqual(r, (n0 + 40) / (n0 + 20))
        self.assertLess(r, 1.95)
        self.assertAlmostEqual(race_factor([], curve, n0), 1.0)


class CausalityTests(unittest.TestCase):
    def test_current_stint_uses_laps_up_to_l_only(self) -> None:
        race = _two_stints(9, C3, C4)
        current = race[14]
        mutated = race[:15] + [replace(s, lap_time_ms=s.lap_time_ms + 5000) for s in race[15:]]
        self.assertEqual(observed_current_stint(race, current), observed_current_stint(mutated, current))
        self.assertAlmostEqual(observed_current_stint(race, current)[0]["slope_ms"], 50.0, delta=0.5)

    def test_not_promoted_means_phase5_v2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(active_version(Path(tmp)))
            (Path(tmp) / "active.json").write_text(json.dumps({"active": "ns1"}), encoding="utf-8")
            self.assertEqual(active_version(Path(tmp)), "ns1")


class SimulatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.model = fit_next_stint([s for i, (a, b) in enumerate(PAIRS) for s in _two_stints(100 + i, a, b)])
        self.race = _race(9, "Z", slope_ms=40.0)
        self.prior = _prior(40.0)

    def test_labels_and_changes_only_with_a_model(self) -> None:
        v2 = simulate(self.race[14], self.race, self.prior, total_laps=TOTAL)
        ns = simulate(self.race[14], self.race, self.prior, total_laps=TOTAL, next_stint=self.model)
        self.assertEqual(v2["next_stint_model"], "phase5_v2")
        self.assertEqual(ns["next_stint_model"], "ns1")
        self.assertNotEqual(v2["best"]["total_ms"], ns["best"]["total_ms"])
        json.dumps(ns)

    def test_future_laps_do_not_change_the_plan(self) -> None:
        mutated = self.race[:15] + [replace(s, lap_time_ms=s.lap_time_ms + 4000) for s in self.race[15:]]
        a = simulate(self.race[14], self.race, self.prior, total_laps=TOTAL, next_stint=self.model)
        b = simulate(self.race[14], mutated, self.prior, total_laps=TOTAL, next_stint=self.model)
        self.assertEqual(a["best"], b["best"])


if __name__ == "__main__":
    unittest.main()
