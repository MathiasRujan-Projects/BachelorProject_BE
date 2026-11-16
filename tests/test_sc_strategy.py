"""Strategy under a safety car / VSC: per-lap stop cost, robust call, and the live wiring."""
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

from telemetry import live_race_engineer as lre  # noqa: E402
from telemetry.live_race_engineer import LiveOrchestrator, MemoryLapSource, MemoryProgress  # noqa: E402
from telemetry.race_brief import plan_radio, plan_track_decision, plan_track_radio  # noqa: E402
from telemetry.radio_voice import local_reply  # noqa: E402
from telemetry.sc_strategy import (  # noqa: E402
    BOX,
    STAND_BY,
    STAY_OUT,
    MAX_LOSS_MS,
    STOP_FACTORS,
    brief_decision,
    decide_under_track_status,
    decision_line,
    period_for_event,
    stop_cost_for_lap,
    unavailable,
)
from telemetry.strategy_sim import PIT_LOSS_MS, enumerate_plans, simulate  # noqa: E402
from telemetry.strategy_model import build_state  # noqa: E402
from telemetry.track_status import TrackEvent, TrackStatusWatcher  # noqa: E402
from tests.test_strategy_model import _race  # noqa: E402
from tests.test_strategy_sim import TOTAL, _prior  # noqa: E402


def forced_stop_race():
    """Two-compound rule not met yet: a stop is compulsory."""
    race = _race(9, "Z", slope_ms=60.0, wear_rate=1.2)
    return race, race[14], _prior(60.0)


def optional_stop_race(slope_ms: float, lap_index: int):
    """Rule already met by an earlier stop, so staying out to the flag is a valid plan."""
    race = _race(9, "Z", slope_ms=slope_ms, wear_rate=0.5, pit_after=10)
    race = [s if s.lap_number <= 10 else replace(s, compound_at_start=17) for s in race]
    return race, race[lap_index], _prior(slope_ms)


def decide(race, cur, prior, **kw):
    kw.setdefault("period", "sc")
    return decide_under_track_status(
        cur, race, prior, box_lap=cur.lap_number + 1, total_laps=TOTAL, **kw
    )


class StopCostTests(unittest.TestCase):
    def test_only_the_cheap_laps_are_discounted(self) -> None:
        cost = stop_cost_for_lap(18_000.0, 0.5, first_lap=16, cheap_laps=1)
        self.assertEqual(cost(16), 9_000.0)
        self.assertEqual(cost(15), 18_000.0)
        self.assertEqual(cost(17), 18_000.0)

    def test_cheap_laps_window(self) -> None:
        cost = stop_cost_for_lap(18_000.0, 0.5, first_lap=16, cheap_laps=3)
        self.assertEqual([cost(n) for n in (15, 16, 17, 18, 19)], [18_000.0, 9_000.0, 9_000.0, 9_000.0, 18_000.0])

    def test_default_behaviour_is_unchanged(self) -> None:
        race, cur, prior = forced_stop_race()
        plain = simulate(cur, race, prior, total_laps=TOTAL)
        flat = simulate(cur, race, prior, total_laps=TOTAL, pit_loss_for_lap=lambda lap: PIT_LOSS_MS)
        self.assertEqual(plain, flat)

    def test_a_cheap_lap_lowers_the_plan_that_stops_on_it(self) -> None:
        race, cur, prior = forced_stop_race()
        state = build_state(cur, race, prior)
        kw = dict(
            total_laps=TOTAL,
            current_compound=cur.compound_at_start,
            used_compounds={cur.compound_at_start},
            compounds=[17],
        )
        base = {p.stops[0][0]: p.total_ms for p in enumerate_plans(state, prior, **kw) if len(p.stops) == 1}
        cheap = {
            p.stops[0][0]: p.total_ms
            for p in enumerate_plans(
                state, prior, pit_loss_for_lap=stop_cost_for_lap(PIT_LOSS_MS, 0.5, cur.lap_number + 1), **kw
            )
            if len(p.stops) == 1
        }
        first = cur.lap_number + 1
        self.assertAlmostEqual(base[first] - cheap[first], PIT_LOSS_MS * 0.5, places=3)
        self.assertAlmostEqual(base[first + 1], cheap[first + 1], places=3)


class DecisionTests(unittest.TestCase):
    def test_compulsory_stop_is_made_while_it_is_cheap(self) -> None:
        d = decide(*forced_stop_race())
        self.assertTrue(d["available"])
        self.assertEqual(d["action"], BOX)
        self.assertEqual([s["name"] for s in d["scenarios"]], ["low", "central", "high"])
        gains = [s["box_now_vs_stay_s"] for s in d["scenarios"]]
        self.assertLess(gains[0], 0)
        self.assertLess(gains[1], 0)
        self.assertLessEqual(gains[2], MAX_LOSS_MS / 1000.0)  # a stop that saves nothing is not a loss
        self.assertIsNotNone(d["compound"])
        self.assertEqual(decision_line(d), f"Box, box. {d['compound']}.")

    def test_no_degradation_and_rule_met_stays_out(self) -> None:
        d = decide(*optional_stop_race(0.0, 24))
        self.assertEqual(d["action"], STAY_OUT)
        self.assertTrue(all(s["box_now_vs_stay_s"] > 0 for s in d["scenarios"]))
        self.assertEqual(decision_line(d), "Stay out, stay out.")

    def test_estimates_that_disagree_give_no_call(self) -> None:
        d = decide(*optional_stop_race(40.0, 24))
        self.assertEqual(d["action"], STAND_BY)
        gains = [s["box_now_vs_stay_s"] for s in d["scenarios"]]
        self.assertLess(gains[0], 0)
        self.assertGreater(gains[-1], 0)
        self.assertEqual(decision_line(d), "No clear call.")

    def test_a_cheaper_stop_never_makes_boxing_less_attractive(self) -> None:
        for slope, idx in ((0.0, 24), (20.0, 24), (40.0, 29), (60.0, 34)):
            d = decide(*optional_stop_race(slope, idx))
            gains = [s["box_now_vs_stay_s"] for s in d["scenarios"]]
            self.assertEqual(gains, sorted(gains), (slope, idx))

    def test_vsc_saves_less_than_a_full_safety_car(self) -> None:
        args = optional_stop_race(40.0, 24)
        sc = decide(*args, period="sc")
        vsc = decide(*args, period="vsc")
        sc_c = next(s for s in sc["scenarios"] if s["name"] == "central")["box_now_vs_stay_s"]
        vsc_c = next(s for s in vsc["scenarios"] if s["name"] == "central")["box_now_vs_stay_s"]
        self.assertLess(sc_c, vsc_c)
        self.assertEqual(vsc["period"], "vsc")

    def test_min_gain_decides_what_counts_as_a_gain(self) -> None:
        args = optional_stop_race(60.0, 29)
        self.assertEqual(decide(*args, min_gain_ms=1500.0)["action"], STAND_BY)
        self.assertEqual(decide(*args, min_gain_ms=100_000.0)["action"], STAY_OUT)
        self.assertEqual(decide(*args, min_gain_ms=-100_000.0, max_loss_ms=100_000.0)["action"], BOX)

    def test_a_worst_case_that_loses_time_blocks_the_box(self) -> None:
        args = optional_stop_race(60.0, 29)  # central gains, the worst estimate loses
        self.assertEqual(decide(*args, min_gain_ms=1000.0)["action"], STAND_BY)
        self.assertEqual(decide(*args, min_gain_ms=1000.0, max_loss_ms=100_000.0)["action"], BOX)

    def test_green_calibration_is_never_used(self) -> None:
        race, cur, prior = forced_stop_race()
        junk = object()
        d = decide(race, cur, prior, window_calibration=junk, pit_loss_for_lap=lambda lap: 0.0)
        self.assertEqual(d["action"], BOX)

    def test_future_laps_do_not_change_the_call(self) -> None:
        race, cur, prior = forced_stop_race()
        mutated = race[:15] + _race(9, "Z", slope_ms=999.0, pit_after=20)[15:]
        self.assertEqual(decide(race, cur, prior), decide(mutated, cur, prior))

    def test_the_output_says_it_rests_on_assumed_numbers(self) -> None:
        d = decide(*forced_stop_race())
        self.assertTrue(d["assumption"])
        self.assertTrue(any("real F1" in item for item in d["limits"]))
        measured = decide(*forced_stop_race(), factors_measured=True)
        self.assertFalse(measured["assumption"])
        json.dumps(d)

    def test_custom_factors_are_used(self) -> None:
        free = {"sc": {"low": 0.0, "central": 0.0, "high": 0.0}}
        d = decide(*forced_stop_race(), factors=free)
        self.assertTrue(all(s["stop_cost_s"] == 0.0 for s in d["scenarios"]))

    def test_factors_are_ordered_and_inside_the_green_loss(self) -> None:
        for period, table in STOP_FACTORS.items():
            self.assertLess(table["low"], table["central"], period)
            self.assertLess(table["central"], table["high"], period)
            self.assertTrue(0.0 < table["low"] and table["high"] <= 1.0, period)
        self.assertLess(STOP_FACTORS["sc"]["central"], STOP_FACTORS["vsc"]["central"])


class RefusalTests(unittest.TestCase):
    def test_stale_lap_data_is_not_used(self) -> None:
        race, cur, prior = forced_stop_race()
        d = decide_under_track_status(cur, race, prior, period="sc", box_lap=cur.lap_number + 3, total_laps=TOTAL)
        self.assertFalse(d["available"])
        self.assertEqual(d["action"], STAND_BY)
        self.assertIn("behind", d["reason"])
        self.assertEqual(decision_line(d), "Strategy unavailable.")

    def test_unknown_total_laps(self) -> None:
        race, cur, prior = forced_stop_race()
        d = decide_under_track_status(cur, race, prior, period="sc", box_lap=cur.lap_number + 1, total_laps=None)
        self.assertFalse(d["available"])

    def test_unknown_period(self) -> None:
        race, cur, prior = forced_stop_race()
        d = decide_under_track_status(cur, race, prior, period="red", box_lap=cur.lap_number + 1, total_laps=TOTAL)
        self.assertFalse(d["available"])

    def test_no_clean_lap_uses_provisional_plan_when_simulated(self) -> None:
        race = _race(9, "Z")
        d = decide_under_track_status(race[0], race[:1], _prior(), period="sc", box_lap=2, total_laps=TOTAL)
        self.assertTrue(d["available"])
        self.assertIn(d["action"], ("BOX", "STAY_OUT", "STAND_BY"))

    def test_period_for_event(self) -> None:
        self.assertEqual(period_for_event("sc_deployed"), "sc")
        self.assertEqual(period_for_event("vsc_deployed"), "vsc")
        self.assertIsNone(period_for_event("restart"))
        self.assertIsNone(period_for_event("red_flag"))


class BriefTests(unittest.TestCase):
    def sc_brief(self):
        base = plan_radio({}, lap=15, live_lap=16, session_uid=9, vehicle_idx=21, action="STAY_OUT")
        return plan_track_radio(base, TrackEvent("sc_deployed", "sc", lap=16, session_time=1.0))

    def test_box_becomes_the_brief_action(self) -> None:
        d = decide(*forced_stop_race())
        brief = plan_track_decision(self.sc_brief(), d)
        self.assertEqual(brief["action"], "BOX")
        self.assertEqual(brief["radio_line"], decision_line(d))
        self.assertTrue(brief["speak"])
        self.assertEqual(brief["track"]["phase"], "sc")
        self.assertTrue(brief["strategy"]["box_this_lap"])
        self.assertTrue(brief["strategy"]["assumption"])

    def test_stand_by_speaks_but_makes_no_call(self) -> None:
        d = decide(*optional_stop_race(40.0, 24))
        brief = plan_track_decision(self.sc_brief(), d)
        self.assertIsNone(brief["action"])
        self.assertEqual(brief["radio_line"], "No clear call.")
        self.assertTrue(brief["speak"])

    def test_unavailable_speaks_and_makes_no_call(self) -> None:
        brief = plan_track_decision(self.sc_brief(), unavailable("sc", "strategy failed"))
        self.assertIsNone(brief["action"])
        self.assertEqual(brief["radio_line"], "Strategy unavailable.")
        self.assertFalse(brief["strategy"]["available"])

    def test_brief_decision_is_json(self) -> None:
        json.dumps(brief_decision(decide(*forced_stop_race())))
        json.dumps(brief_decision(unavailable("sc", "x")))

    def test_driver_can_ask_why(self) -> None:
        brief = plan_track_decision(self.sc_brief(), decide(*forced_stop_race()))
        reply = local_reply("should we box", brief)
        self.assertTrue(reply.startswith("Safety car is out."))


def _source(laps_done: int) -> MemoryLapSource:
    race = _race(9, "Z", slope_ms=60.0, wear_rate=1.2)
    src = MemoryLapSource(race, session_uid=9, vehicle_idx=21, total_laps=TOTAL)
    for n in range(1, laps_done + 1):
        src.complete(n)
    return src


def _orch(src: MemoryLapSource, last: int | None) -> LiveOrchestrator:
    progress = MemoryProgress()
    if last is not None:
        progress.set(9, 21, last)
    return LiveOrchestrator(source=src, progress=progress, strategy_prior=_prior(60.0), emit=False)


def sc_event(lap: int, kind: str = "sc_deployed") -> TrackEvent:
    return TrackEvent(kind=kind, phase="sc" if kind == "sc_deployed" else "vsc", lap=lap, session_time=10.0)


class OrchestratorTests(unittest.TestCase):
    def test_decision_at_the_end_of_the_last_completed_lap(self) -> None:
        d = _orch(_source(15), 15).track_decision(sc_event(16))
        self.assertTrue(d["available"])
        self.assertEqual(d["box_lap"], 16)
        self.assertEqual(d["action"], BOX)

    def test_other_events_have_no_decision(self) -> None:
        orch = _orch(_source(15), 15)
        self.assertIsNone(orch.track_decision(sc_event(16, "restart")))

    def test_unprocessed_laps_are_caught_up_first(self) -> None:
        orch = _orch(_source(15), 12)
        d = orch.track_decision(sc_event(16))
        self.assertTrue(d["available"])
        self.assertEqual(orch.last_processed_lap, 15)

    def test_lap_data_that_cannot_catch_up_is_refused(self) -> None:
        d = _orch(_source(12), 12).track_decision(sc_event(16))
        self.assertFalse(d["available"])
        self.assertIn("behind", d["reason"])

    def test_no_strategy_model_is_unavailable_not_an_error(self) -> None:
        orch = _orch(_source(15), 15)
        orch.strategy_prior = None
        d = orch.track_decision(sc_event(16))
        self.assertFalse(d["available"])
        self.assertIn("not loaded", d["reason"])

    def test_a_failure_becomes_an_unavailable_decision(self) -> None:
        orch = _orch(_source(15), 15)
        with mock.patch.object(lre, "decide_under_track_status", side_effect=RuntimeError("boom")):
            d = orch.track_decision(sc_event(16))
        self.assertFalse(d["available"])
        self.assertEqual(decision_line(d), "Strategy unavailable.")


def snap(status: int, lap: int = 16) -> dict:
    return {
        "session_uid": 9,
        "player_car_index": 21,
        "session_time": 50.0,
        "lap": {"current_lap_num": lap},
        "session_data": {"safety_car_status": status},
        "events_recent": [],
    }


class LiveFlowTests(unittest.TestCase):
    def _run(self, orch, snaps):
        store = {"brief": plan_radio({}, lap=15, live_lap=16, session_uid=9, vehicle_idx=21, action="STAY_OUT")}
        published = []

        def commit(radio, path=None):
            store["brief"] = radio
            return radio

        watcher = TrackStatusWatcher(debounce=1)
        with (
            mock.patch.object(lre, "read_brief", lambda: store["brief"]),
            mock.patch.object(lre, "commit_radio", commit),
            mock.patch.object(lre, "publish_live_message", lambda **kw: published.append(kw)),
        ):
            for s in snaps:
                lre.react_to_track_events(watcher, s, decider=orch.track_decision)
        return published, store["brief"]

    def test_stand_by_first_then_the_call(self) -> None:
        published, brief = self._run(_orch(_source(15), 15), [snap(0), snap(1)])
        compound = brief["strategy"]["plan"].split()[-1].rstrip(",")
        self.assertEqual(
            [p["text"] for p in published],
            [
                "Safety car deployed. Stand by.",
                f"Box, box. {compound}. Check tyre selection on the MFD and confirm the stop.",
            ],
        )
        self.assertTrue(all(p["kind"] == "track" for p in published))
        self.assertEqual(brief["action"], "BOX")
        self.assertEqual(brief["track"]["phase"], "sc")

    def test_green_again_gets_no_second_message(self) -> None:
        published, _ = self._run(_orch(_source(15), 15), [snap(0), snap(1), snap(0, lap=18)])
        self.assertEqual([p["text"] for p in published][-1], "Green flag.")
        self.assertEqual(len(published), 3)

    def test_a_decider_that_raises_does_not_stop_the_radio(self) -> None:
        orch = mock.Mock()
        orch.track_decision.side_effect = RuntimeError("boom")
        published, _ = self._run(orch, [snap(0), snap(1)])
        self.assertEqual([p["text"] for p in published], ["Safety car deployed. Stand by."])

    def test_red_flag_is_not_a_safety_car_decision(self) -> None:
        orch = mock.Mock()
        watcher = TrackStatusWatcher(debounce=1)
        red = {"event_type": "RDFL", "event_details": {}, "timestamp": 3.0}
        with (
            mock.patch.object(lre, "read_brief", lambda: plan_radio({}, lap=15, live_lap=16, action="STAY_OUT")),
            mock.patch.object(lre, "publish_radio"),
        ):
            lre.react_to_track_events(watcher, snap(0), decider=orch.track_decision)
            out = lre.react_to_track_events(watcher, {**snap(0), "events_recent": [red]}, decider=orch.track_decision)
        self.assertEqual(len(out), 1)
        orch.track_decision.assert_not_called()


if __name__ == "__main__":
    unittest.main()
