"""Competitive pit window announcements: phases, silence, and radio priority."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.pit_window_radio import (  # noqa: E402
    PLAN_COMMIT_LAPS,
    advance_window_radio,
    contiguous_band,
)
from telemetry.race_brief import plan_radio  # noqa: E402
from telemetry.radio_clips import window_clips  # noqa: E402
from telemetry.radio_orchestrator import orchestrate  # noqa: E402


def _strategy(
    first: int,
    last: int,
    target: int,
    compound: str = "C5",
    reason: str = "in_or_before_window",
    mandatory: bool = False,
    *,
    call: str | None = None,
):
    resolved_call = call
    if resolved_call is None:
        resolved_call = "BOX" if reason in ("mandatory", "only_option", "window_closing", "box_now_cheaper") else "STAY_OUT"
    return {
        "available": True,
        "pit_window": {"first_lap": first, "last_lap": last, "laps": list(range(first, last + 1))},
        "target_lap": target,
        "recommended_compound": compound,
        "recommended_tyre": {"C5": "softs", "C4": "mediums", "C3": "hards"}.get(compound),
        "call_reason": reason,
        "mandatory_stop": mandatory,
        "call": resolved_call,
    }


class BandTests(unittest.TestCase):
    def test_a_hole_is_not_spoken_as_a_legal_lap(self) -> None:
        self.assertEqual(contiguous_band([18, 19, 20, 24, 25], 19), (18, 20))
        self.assertEqual(contiguous_band([18, 19, 20, 24, 25], 24), (24, 25))


class PhaseTests(unittest.TestCase):
    def test_open_close_expire_and_recalculate(self) -> None:
        state: dict = {}
        event, state = advance_window_radio(state, strategy=_strategy(18, 22, 20), live_lap=16, pitted=False)
        self.assertEqual(event["phase"], "approaching")
        self.assertIn("Opens lap 18", event["line"])
        self.assertIn("Box on lap 20", event["line"])

        again, state = advance_window_radio(state, strategy=_strategy(18, 22, 20), live_lap=17, pitted=False)
        self.assertIsNone(again)

        shifted, state = advance_window_radio(state, strategy=_strategy(19, 23, 21), live_lap=17, pitted=False)
        self.assertIsNone(shifted)

        opened, state = advance_window_radio(state, strategy=_strategy(18, 22, 20), live_lap=18, pitted=False)
        self.assertEqual(opened["phase"], "open")
        self.assertIn("Box when ready", opened["line"])

        target, state = advance_window_radio(state, strategy=_strategy(18, 22, 20), live_lap=20, pitted=False)
        self.assertEqual(target["phase"], "target")

        stayed, state = advance_window_radio(state, strategy=_strategy(21, 25, 23, compound="C4"), live_lap=21, pitted=False)
        self.assertEqual(stayed["phase"], "staying_out")

        updated, state = advance_window_radio(state, strategy=_strategy(21, 26, 24, compound="C4"), live_lap=22, pitted=False)
        self.assertEqual(updated["phase"], "open")

        closing, state = advance_window_radio(state, strategy=_strategy(21, 26, 24, compound="C4"), live_lap=26, pitted=False)
        self.assertEqual(closing["phase"], "closing")

        expired, state = advance_window_radio(state, strategy=_strategy(21, 26, 24, compound="C4"), live_lap=27, pitted=False)
        self.assertEqual(expired["phase"], "expired")
        self.assertEqual(state, {})

    def test_staying_out_suppressed_while_phase5_calls_box(self) -> None:
        _, state = advance_window_radio(
            {},
            strategy=_strategy(20, 24, 22, reason="box_now_cheaper", call="BOX"),
            live_lap=18,
            pitted=False,
        )
        _, state = advance_window_radio(
            state,
            strategy=_strategy(20, 24, 22, reason="box_now_cheaper", call="BOX"),
            live_lap=20,
            pitted=False,
        )
        event, _state = advance_window_radio(
            state,
            strategy=_strategy(21, 25, 23, reason="box_now_cheaper", call="BOX"),
            live_lap=24,
            pitted=False,
        )
        self.assertIsNone(event)

    def test_a_large_move_is_a_strategy_update(self) -> None:
        state: dict = {}
        for lap in (16, 17, 18):
            _, state = advance_window_radio(state, strategy=_strategy(18, 22, 20), live_lap=lap, pitted=False)
        event = None
        strat = _strategy(18, 28, 26)
        for lap in (18, 19, 20)[:PLAN_COMMIT_LAPS]:
            event, state = advance_window_radio(state, strategy=strat, live_lap=lap, pitted=False)
        self.assertIsNotNone(event)
        assert event is not None
        self.assertEqual(event["phase"], "strategy_update")
        self.assertIn("Box on lap 26", event["line"])
        again, _state = advance_window_radio(state, strategy=strat, live_lap=19, pitted=False)
        self.assertIsNone(again)

    def test_same_last_with_a_new_target_is_a_strategy_update(self) -> None:
        state = {
            "announced": "target",
            "first": 30,
            "last": 41,
            "target": 41,
            "compound": "softs",
            "said_stay": False,
        }
        event = None
        strat = _strategy(32, 41, 41)
        for _ in range(PLAN_COMMIT_LAPS):
            event, state = advance_window_radio(state, strategy=strat, live_lap=41, pitted=False)
        self.assertIsNotNone(event)
        assert event is not None
        self.assertEqual(event["phase"], "strategy_update")
        self.assertIn("Box on lap 41", event["line"])

    def test_compound_change_on_the_same_band_is_spoken(self) -> None:
        state = {
            "announced": "target",
            "first": 38,
            "last": 42,
            "target": 40,
            "compound": "softs",
            "compound_stable": 1,
            "plan_fp": [40, "softs", 1, False],
        }
        strat = {
            **_strategy(38, 42, 40, compound="C4"),
            "stops": [{"lap": 40, "compound_name": "mediums"}],
            "recommended_tyre": "mediums",
        }
        event = None
        for _ in range(PLAN_COMMIT_LAPS):
            event, state = advance_window_radio(
                state,
                strategy=strat,
                live_lap=40,
                pitted=False,
            )
        self.assertIsNotNone(event)
        assert event is not None
        self.assertEqual(event["phase"], "strategy_update")
        self.assertIn("Mediums", event["line"])
        self.assertIn("Tyre call changed.", event["line"])

    def test_a_target_after_a_pit_is_spoken_again(self) -> None:
        strat = _strategy(18, 22, 20)
        brief = plan_radio({}, lap=19, live_lap=20, action="STAY_OUT", strategy=strat)
        self.assertEqual(brief["radio_code"], "pit_window:target")
        pitted = plan_radio(brief, lap=20, live_lap=21, action="STAY_OUT", strategy=strat, pitted=True)
        self.assertFalse(pitted["radio_memory"]["topics"].get("pit_window", {}).get("armed"))
        again = plan_radio(
            pitted,
            lap=30,
            live_lap=31,
            action="STAY_OUT",
            strategy=_strategy(32, 36, 34),
        )
        self.assertTrue(again["speak"])
        self.assertTrue(str(again["radio_code"]).startswith("pit_window:"))

    def test_unspoken_window_is_not_committed(self) -> None:
        strat = _strategy(18, 22, 20)
        blocked = plan_radio(
            {},
            lap=15,
            live_lap=16,
            action="BOX",
            repair_reasons=["Front wing"],
            strategy=strat,
        )
        self.assertTrue(blocked["radio_code"].startswith("repair:"))
        self.assertFalse(blocked["window_radio"].get("announced"))
        nxt = plan_radio(blocked, lap=16, live_lap=17, action="STAY_OUT", strategy=strat)
        self.assertEqual(nxt["radio_code"], "pit_window:approaching")
        self.assertTrue(nxt["speak"])

    def test_rolling_one_lap_target_is_not_re_announced(self) -> None:
        state = {"announced": "target", "first": 26, "last": 26, "target": 26, "said_stay": True}
        event, _state = advance_window_radio(
            state, strategy=_strategy(27, 27, 27), live_lap=27, pitted=False
        )
        self.assertIsNone(event)

    def test_mandatory_and_a_pit_stop_do_not_use_the_window(self) -> None:
        event, _state = advance_window_radio(
            {}, strategy=_strategy(18, 22, 20, reason="mandatory", mandatory=True), live_lap=22, pitted=False
        )
        self.assertIsNone(event)
        event, state = advance_window_radio({"announced": "open", "first": 18, "last": 22, "target": 20}, strategy=_strategy(18, 22, 20), live_lap=19, pitted=True)
        self.assertIsNone(event)
        self.assertEqual(state, {})


class RadioPriorityTests(unittest.TestCase):
    def _plan(self, **kwargs):
        return plan_radio({}, lap=15, live_lap=16, action="STAY_OUT", strategy=_strategy(18, 22, 20), **kwargs)

    def test_the_window_is_spoken_once_and_damage_outranks_it(self) -> None:
        first = self._plan()
        self.assertEqual(first["radio_code"], "pit_window:approaching")
        self.assertTrue(first["speak"])
        self.assertEqual(first["importance"], 4)
        second = plan_radio(first, lap=16, live_lap=17, action="STAY_OUT", strategy=_strategy(18, 22, 20))
        self.assertFalse(second["speak"])
        damage = plan_radio(
            {},
            lap=15,
            live_lap=16,
            action="BOX",
            repair_reasons=["Front wing"],
            strategy=_strategy(18, 22, 20),
        )
        self.assertTrue(damage["radio_code"].startswith("repair:"))
        self.assertEqual(damage["importance"], 5)

    def test_a_mandatory_stop_stays_a_box_call(self) -> None:
        brief = plan_radio(
            {},
            lap=21,
            live_lap=22,
            action="BOX",
            strategy=_strategy(18, 22, 22, reason="mandatory", mandatory=True),
        )
        self.assertEqual(brief["radio_code"], "box")
        self.assertEqual(brief["importance"], 5)

    def test_clips_assemble_laps_and_the_compound(self) -> None:
        brief = self._plan()
        clips = window_clips(brief)
        self.assertEqual(clips[0]["template"], "WINDOW_APPROACHING")
        self.assertEqual(clips[0]["values"], {"opens": 18, "closes": 22, "target": 20})
        plan = orchestrate(brief, kind="lap_radio")
        self.assertEqual(plan["planner"], "rules")
        self.assertEqual(plan["clips"], clips)


if __name__ == "__main__":
    unittest.main()
