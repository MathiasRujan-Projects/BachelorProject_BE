"""Per-lap overtaking probability: classification of a pair, the logistic, and a fit."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.overtake_model import CLOSE_GAP_S, OvertakeModel, fit, pairs_from_laps  # noqa: E402


def _lap(car: int, lap: int, pos: int, t_end: float, time_s: float, pitted: int = 0) -> dict:
    return {
        "vehicle_idx": car,
        "lap_number": lap,
        "position_end": pos,
        "session_time_end": t_end,
        "lap_time_ms": int(time_s * 1000),
        "pitted": pitted,
    }


class ProbabilityTests(unittest.TestCase):
    def test_a_gap_beyond_the_close_window_never_passes(self) -> None:
        m = OvertakeModel(intercept=0.0, slope=20.0)
        self.assertEqual(m.p(2.0, CLOSE_GAP_S), 0.0)
        self.assertGreater(m.p(2.0, CLOSE_GAP_S - 0.01), 0.9)

    def test_a_faster_car_is_more_likely_to_pass(self) -> None:
        m = OvertakeModel(intercept=-5.5, slope=10.3)
        self.assertLess(m.p(0.1, 0.4), 0.05)
        self.assertGreater(m.p(0.7, 0.4), 0.7)
        self.assertLess(m.p(0.1, 0.4), m.p(0.5, 0.4))


class FitTests(unittest.TestCase):
    def test_too_few_pairs_keep_the_default(self) -> None:
        self.assertFalse(fit([(0.5, 0.4, True)] * 10).fitted)

    def test_a_step_change_is_recovered(self) -> None:
        pairs = [(0.0, 0.4, False)] * 80 + [(1.0, 0.4, True)] * 80 + [(0.5, 2.0, False)] * 40
        m = fit(pairs)
        self.assertTrue(m.fitted)
        self.assertEqual(m.n_pairs, 160)
        self.assertLess(m.p(0.0, 0.4), 0.3)
        self.assertGreater(m.p(1.0, 0.4), 0.7)


class PairsTests(unittest.TestCase):
    def test_neighbours_that_swap_are_a_pass(self) -> None:
        # Two cars 0.5 s apart at the end of lap 5; the car behind is 1 s faster on lap 6 and swaps.
        laps = [
            _lap(0, 5, 1, 500.0, 90.0),
            _lap(1, 5, 2, 500.5, 90.0),
            _lap(0, 6, 2, 591.0, 91.0),
            _lap(1, 6, 1, 590.5, 90.0),
        ]
        pairs = pairs_from_laps(laps, [])
        self.assertEqual(pairs, [(1.0, 0.5, True)])

    def test_a_safety_car_lap_is_dropped(self) -> None:
        laps = [
            _lap(0, 5, 1, 500.0, 90.0),
            _lap(1, 5, 2, 500.5, 90.0),
            _lap(0, 6, 2, 591.0, 91.0),
            _lap(1, 6, 1, 590.5, 90.0),
        ]
        self.assertEqual(pairs_from_laps(laps, [(400.0, 600.0, "sc")]), [])

    def test_a_pitting_car_is_dropped(self) -> None:
        laps = [
            _lap(0, 5, 1, 500.0, 90.0, pitted=1),
            _lap(1, 5, 2, 500.5, 90.0),
            _lap(0, 6, 2, 591.0, 91.0),
            _lap(1, 6, 1, 590.5, 90.0),
        ]
        self.assertEqual(pairs_from_laps(laps, []), [])


if __name__ == "__main__":
    unittest.main()
