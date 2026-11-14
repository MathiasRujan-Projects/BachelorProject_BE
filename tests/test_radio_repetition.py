"""State-based radio repeat rules: fuel, box, pit window, safety-critical."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.race_brief import plan_radio  # noqa: E402
from telemetry.radio_repeat import (  # noqa: E402
    FUEL_CRITICAL_CLEAR_LAPS,
    FUEL_CRITICAL_ENTER_LAPS,
    FUEL_CRITICAL_WORSEN_LAPS,
    adjust_fuel_critical_hits,
    sync_fuel_armed_state,
)
from telemetry.radio_importance import empty_radio_memory  # noqa: E402


def _strategy(first: int, last: int, target: int, **extra) -> dict:
    return {
        "available": True,
        "pit_window": {"first_lap": first, "last_lap": last, "laps": list(range(first, last + 1))},
        "target_lap": target,
        "recommended_tyre": "softs",
        "call": extra.get("call", "STAY_OUT"),
        "call_reason": extra.get("call_reason", "in_or_before_window"),
        "mandatory_stop": bool(extra.get("mandatory_stop")),
    }


class FuelHysteresisTests(unittest.TestCase):
    def test_margin_wobble_does_not_reopen_radio(self) -> None:
        forecast = {"available": True, "fuel_margin_laps": FUEL_CRITICAL_ENTER_LAPS - 0.2}
        brief = plan_radio(
            {},
            lap=5,
            live_lap=6,
            action="STAY_OUT",
            forecast=forecast,
        )
        self.assertEqual(brief["radio_code"], "fuel_critical")
        self.assertTrue(brief["speak"])
        for lap, margin in ((6, -0.05), (7, 0.05), (8, -0.1)):
            brief = plan_radio(
                brief,
                lap=lap,
                live_lap=lap + 1,
                action="STAY_OUT",
                forecast={"available": True, "fuel_margin_laps": margin},
            )
            self.assertNotEqual(brief["radio_code"], "fuel_critical", f"lap {lap} margin {margin}")
            self.assertFalse(brief["speak"])

    def test_worsening_deficit_speaks_again(self) -> None:
        forecast = {"available": True, "fuel_margin_laps": -0.5}
        brief = plan_radio({}, lap=10, live_lap=11, action="STAY_OUT", forecast=forecast)
        self.assertTrue(brief["speak"])
        brief = plan_radio(
            brief,
            lap=11,
            live_lap=12,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": -0.55},
        )
        self.assertFalse(brief["speak"])
        brief = plan_radio(
            brief,
            lap=12,
            live_lap=13,
            action="STAY_OUT",
            forecast={
                "available": True,
                "fuel_margin_laps": -0.5 - FUEL_CRITICAL_WORSEN_LAPS - 0.05,
            },
        )
        self.assertEqual(brief["radio_code"], "fuel_critical")
        self.assertTrue(brief["speak"])

    def test_clears_only_above_clear_threshold(self) -> None:
        memory = empty_radio_memory()
        hits = adjust_fuel_critical_hits(
            [],
            margin_laps=FUEL_CRITICAL_ENTER_LAPS - 0.5,
            pitted=False,
            memory=memory,
        )
        self.assertEqual(len(hits), 1)
        sync_fuel_armed_state(memory, margin_laps=FUEL_CRITICAL_ENTER_LAPS - 0.2, pitted=False)
        self.assertTrue(memory["topics"]["fuel_critical"]["armed"])
        sync_fuel_armed_state(memory, margin_laps=FUEL_CRITICAL_CLEAR_LAPS + 0.2, pitted=False)
        self.assertFalse(memory["topics"]["fuel_critical"]["armed"])


class PitWindowRepeatTests(unittest.TestCase):
    def test_open_phase_not_repeated_without_context_change(self) -> None:
        strat = _strategy(20, 26, 25)
        brief = plan_radio({}, lap=18, live_lap=19, action="STAY_OUT", strategy=strat)
        self.assertEqual(brief["radio_code"], "pit_window:approaching")
        opened = plan_radio(brief, lap=19, live_lap=20, action="STAY_OUT", strategy=strat)
        self.assertEqual(opened["radio_code"], "pit_window:open")
        for lap in (20, 21, 22, 23):
            opened = plan_radio(
                opened,
                lap=lap,
                live_lap=lap + 1,
                action="STAY_OUT",
                strategy=strat,
                wear_delta=0.4,
                tyre_age=6,
            )
            self.assertFalse(opened["speak"], f"unexpected repeat on lap {lap}")


class BoxRepeatTests(unittest.TestCase):
    def test_mandatory_closing_box_uses_box_this_lap_for_repeat(self) -> None:
        strat = _strategy(20, 22, 22, call="BOX", call_reason="window_closing", mandatory_stop=True)
        strat["box_this_lap"] = False
        brief = plan_radio({}, lap=20, live_lap=21, action="BOX", strategy=dict(strat))
        self.assertEqual(brief["radio_code"], "box")
        strat2 = dict(strat, box_this_lap=True)
        again = plan_radio(brief, lap=21, live_lap=22, action="BOX", strategy=strat2)
        self.assertTrue(again["speak"])
        quiet = plan_radio(again, lap=22, live_lap=23, action="BOX", strategy=dict(strat))
        self.assertFalse(quiet["speak"])

    def test_mandatory_box_not_every_lap(self) -> None:
        strat = _strategy(35, 37, 37, call="BOX", call_reason="mandatory", mandatory_stop=True)
        laps = []
        brief: dict = {}
        for lap in (35, 36, 37):
            brief = plan_radio(
                brief,
                lap=lap,
                live_lap=lap + 1,
                action="BOX",
                strategy=strat,
            )
            if brief["speak"] and brief["radio_code"] == "box":
                laps.append(lap)
        self.assertEqual(laps, [35, 37])

    def test_imminent_window_repeats_box(self) -> None:
        strat = _strategy(20, 22, 22, call="BOX", call_reason="window_closing", mandatory_stop=True)
        brief = plan_radio({}, lap=20, live_lap=21, action="BOX", strategy=strat)
        self.assertEqual(brief["radio_code"], "box")
        last = plan_radio(brief, lap=22, live_lap=23, action="BOX", strategy=strat)
        self.assertEqual(last["radio_code"], "box")
        self.assertTrue(last["speak"])

    def test_one_essential_ignore_reminder(self) -> None:
        brief = plan_radio({}, lap=12, live_lap=13, action="BOX")
        self.assertTrue(brief["speak"])
        follow = plan_radio(brief, lap=13, live_lap=14, action="BOX")
        self.assertTrue(follow["speak"])
        third = plan_radio(follow, lap=14, live_lap=15, action="BOX")
        self.assertFalse(third["speak"])


class SafetyCriticalTests(unittest.TestCase):
    def test_repair_still_repeats_while_active(self) -> None:
        brief = plan_radio({}, lap=8, live_lap=9, action="BOX", repair_reasons=["Front wing"])
        self.assertTrue(brief["speak"])
        again = plan_radio(brief, lap=9, live_lap=10, action="BOX", repair_reasons=["Front wing"])
        self.assertTrue(again["speak"])
        self.assertTrue(again["radio_code"].startswith("repair:"))

    def test_tyres_limit_repeats_each_lap(self) -> None:
        kwargs = dict(action="STAY_OUT", wear_delta=2.5, tyre_age=14, pace_delta_ms=40)
        brief = plan_radio({}, lap=4, live_lap=5, **kwargs)
        self.assertEqual(brief["radio_code"], "tyres_limit")
        again = plan_radio(brief, lap=5, live_lap=6, **kwargs)
        self.assertEqual(again["radio_code"], "tyres_limit")
        self.assertTrue(again["speak"])


if __name__ == "__main__":
    unittest.main()