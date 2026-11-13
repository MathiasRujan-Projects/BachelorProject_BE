"""Live pit strategy card contract: brief stops, remaining stints, and the read-only stint timeline."""
from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.stint_timeline import stint_history, stint_timeline  # noqa: E402
from telemetry.strategy_model import fit_prior  # noqa: E402
from telemetry.strategy_sim import brief_strategy, simulate  # noqa: E402
from tests.test_strategy_model import _race  # noqa: E402

TOTAL = 40


def _prior():
    return fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))


def _pitted(uid: int, pit_after: int, before: int, after: int):
    laps = _race(uid, "Z", pit_after=pit_after, compound=before)
    return [replace(s, compound_at_start=after) if s.lap_number > pit_after else s for s in laps]


def _strategy(lap: int, stops: list[tuple[int, int]], *, current: int = 18, labels=None, total: int = TOTAL):
    bounds = [lap] + [p for p, _ in stops] + [total]
    codes = [current] + [c for _, c in stops]
    stints = [
        {
            "index": i + 1,
            "compound": code,
            "start_lap": bounds[i] + 1,
            "end_lap": bounds[i + 1],
            "laps": bounds[i + 1] - bounds[i],
            "pit_after": i < len(stops),
            "pit_lap": bounds[i + 1] if i < len(stops) else None,
        }
        for i, code in enumerate(codes)
    ]
    return {
        "available": True,
        "lap": lap,
        "total_laps": total,
        "stops": [{"lap": p, "compound": c} for p, c in stops],
        "stints": stints,
        "cost_basis": {"current_compound": current, "tyre_labels": labels or {}},
    }


class BriefContractTests(unittest.TestCase):
    def test_a_stop_without_a_compound_code_leaves_the_call_intact(self) -> None:
        sim = {
            "available": True,
            "lap_number": 14,
            "total_laps": 36,
            "box_this_lap": False,
            "best": {"stops": [{"lap": 24, "compound_name": "C5"}], "repair_front_wing": False},
            "alternatives": [],
            "pit_window": {"call": "STAY_OUT", "target_lap": 24},
        }
        brief = brief_strategy(sim)
        self.assertTrue(brief["available"])
        self.assertEqual(brief["call"], "STAY_OUT")
        self.assertEqual(brief["stops"], [{"lap": 24, "compound": None, "compound_name": "C5"}])
        self.assertIsNone(brief["stints"])

    def test_stops_keep_the_actual_compound_and_stints_cover_the_rest_of_the_race(self) -> None:
        test = _race(9, "Z", slope_ms=0.0, wear_rate=0.5)
        sim = simulate(test[14], test, _prior(), total_laps=TOTAL)
        brief = brief_strategy(sim)
        self.assertTrue(brief["available"])
        for out, raw in zip(brief["stops"], sim["best"]["stops"]):
            self.assertEqual(out["compound"], raw["compound"])
            self.assertEqual(out["compound_name"], raw["compound_name"])
            self.assertEqual(out["lap"], raw["lap"])
        stints = brief["stints"]
        self.assertEqual(len(stints), len(brief["stops"]) + 1)
        self.assertEqual(stints[0]["start_lap"], 16)
        self.assertEqual(stints[0]["compound"], test[14].compound_at_start)
        self.assertEqual(stints[-1]["end_lap"], TOTAL)
        for stint, stop in zip(stints, brief["stops"]):
            self.assertEqual(stint["end_lap"], stop["lap"])
        self.assertEqual(sum(s["laps"] for s in stints), TOTAL - 15)

    def test_unavailable_brief_is_unchanged(self) -> None:
        self.assertEqual(brief_strategy({"available": False, "reason": "x"}), {"available": False, "reason": "x"})


class HistoryTests(unittest.TestCase):
    def test_one_completed_stint_then_the_active_one(self) -> None:
        laps = _pitted(9, 12, 18, 17)
        hist = stint_history(laps, 20)
        self.assertTrue(hist["complete"])
        self.assertEqual([(s["compound"], s["start_lap"], s["end_lap"]) for s in hist["stints"]], [(18, 1, 12), (17, 13, 20)])

    def test_missing_laps_are_not_bridged(self) -> None:
        laps = [s for s in _race(9, "Z") if s.lap_number != 5]
        hist = stint_history(laps, 20)
        self.assertFalse(hist["complete"])
        self.assertEqual(hist["stints"], [])

    def test_future_laps_are_ignored(self) -> None:
        laps = _pitted(9, 25, 18, 17)
        hist = stint_history(laps, 20)
        self.assertEqual(len(hist["stints"]), 1)
        self.assertEqual(hist["stints"][0]["end_lap"], 20)


class TimelineTests(unittest.TestCase):
    def test_completed_active_and_planned_in_race_order(self) -> None:
        laps = _pitted(9, 12, 18, 17)
        strat = _strategy(20, [(30, 16)], current=17, labels={"16": "softs", "17": "mediums", "18": "hards"})
        tl = stint_timeline(laps, 20, strat, session_uid=9)
        rows = [(e["status"], e["compound"], e["visual"], e["start_lap"], e["end_lap"]) for e in tl["entries"]]
        self.assertEqual(
            rows,
            [("completed", 18, "hards", 1, 12), ("active", 17, "mediums", 13, 30), ("planned", 16, "softs", 31, 40)],
        )
        self.assertEqual(tl["entries"][1]["laps"], 18)
        self.assertEqual(tl["entries"][-1]["end_boundary"], "finish")
        self.assertTrue(tl["history_complete"])
        self.assertEqual(tl["session_uid"], "9")

    def test_unknown_labels_stay_unknown(self) -> None:
        tl = stint_timeline(_race(9, "Z"), 20, _strategy(20, [(30, 17)]))
        self.assertTrue(all(e["visual"] is None for e in tl["entries"]))

    def test_incomplete_history_keeps_the_plan_and_drops_the_past(self) -> None:
        laps = [s for s in _pitted(9, 12, 18, 17) if s.lap_number != 3]
        tl = stint_timeline(laps, 20, _strategy(20, [(30, 16)], current=17))
        self.assertFalse(tl["history_complete"])
        self.assertEqual([e["status"] for e in tl["entries"]], ["active", "planned"])
        self.assertIsNone(tl["entries"][0]["start_lap"])

    def test_history_that_disagrees_with_the_plan_is_not_shown(self) -> None:
        tl = stint_timeline(_race(9, "Z", compound=18), 20, _strategy(20, [], current=16))
        self.assertFalse(tl["history_complete"])
        self.assertEqual(tl["history_reason"], "history_compound_disagrees_with_plan")
        self.assertEqual([e["status"] for e in tl["entries"]], ["active"])

    def test_finished_race_is_all_completed(self) -> None:
        laps = _pitted(9, 12, 18, 17)
        tl = stint_timeline(laps, 40, {"available": False}, total_laps=40)
        self.assertTrue(tl["finished"])
        self.assertEqual([e["status"] for e in tl["entries"]], ["completed", "completed"])
        self.assertEqual(tl["entries"][-1]["end_boundary"], "finish")

    def test_no_plan_shows_the_active_stint_without_an_end(self) -> None:
        tl = stint_timeline(_race(9, "Z"), 20, {"available": False}, total_laps=40)
        self.assertEqual([e["status"] for e in tl["entries"]], ["active"])
        self.assertIsNone(tl["entries"][0]["end_lap"])


if __name__ == "__main__":
    unittest.main()
