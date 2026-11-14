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

    def test_sync_only_disarms(self) -> None:
        memory = empty_radio_memory()
        sync_fuel_armed_state(memory, margin_laps=-1.0, pitted=False)
        self.assertFalse((memory.get("topics") or {}).get("fuel_critical", {}).get("armed"))
        spoken = plan_radio(
            {},
            lap=4,
            live_lap=5,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": -0.5},
        )
        self.assertTrue(spoken["radio_memory"]["topics"]["fuel_critical"]["armed"])
        held = plan_radio(
            spoken,
            lap=5,
            live_lap=6,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": -0.4},
        )
        self.assertTrue(held["radio_memory"]["topics"]["fuel_critical"]["armed"])
        cleared = plan_radio(
            held,
            lap=6,
            live_lap=7,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": FUEL_CRITICAL_CLEAR_LAPS + 0.2},
        )
        self.assertFalse(cleared["radio_memory"]["topics"]["fuel_critical"]["armed"])

    def test_unspoken_entry_is_not_latched(self) -> None:
        blocked = plan_radio(
            {},
            lap=5,
            live_lap=6,
            action="BOX",
            repair_reasons=["Front wing"],
            forecast={"available": True, "fuel_margin_laps": -1.0},
        )
        self.assertTrue(blocked["radio_code"].startswith("repair:"))
        nxt = plan_radio(
            blocked,
            lap=6,
            live_lap=7,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": -1.0},
        )
        self.assertEqual(nxt["radio_code"], "fuel_critical")
        self.assertTrue(nxt["speak"])

    def test_worsening_after_a_spoken_warning(self) -> None:
        brief = plan_radio(
            {},
            lap=8,
            live_lap=9,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": -1.0},
        )
        self.assertEqual(brief["radio_code"], "fuel_critical")
        again = plan_radio(
            brief,
            lap=9,
            live_lap=10,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": -1.5},
        )
        self.assertEqual(again["radio_code"], "fuel_critical")
        self.assertTrue(again["speak"])

    def test_entry_is_any_negative_margin(self) -> None:
        first = plan_radio(
            {},
            lap=2,
            live_lap=3,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": -0.2},
        )
        self.assertEqual(first["radio_code"], "fuel_critical")
        self.assertTrue(first["speak"])
        held = plan_radio(
            first,
            lap=3,
            live_lap=4,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": -0.2},
        )
        self.assertFalse(held["speak"])
        clear = plan_radio(
            held,
            lap=4,
            live_lap=5,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": FUEL_CRITICAL_CLEAR_LAPS + 0.05},
        )
        self.assertFalse(clear["radio_memory"]["topics"]["fuel_critical"]["armed"])
        back = plan_radio(
            clear,
            lap=5,
            live_lap=6,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": -0.05},
        )
        self.assertEqual(back["radio_code"], "fuel_critical")
        self.assertTrue(back["speak"])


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
    def test_active_box_is_not_deduped(self) -> None:
        strat = _strategy(35, 37, 37, call="BOX", call_reason="mandatory", mandatory_stop=True)
        laps = []
        brief: dict = {}
        for lap in (35, 36, 37):
            brief = plan_radio(brief, lap=lap, live_lap=lap + 1, action="BOX", strategy=strat)
            if brief["speak"] and brief["radio_code"] == "box":
                laps.append(lap)
        self.assertEqual(laps, [35, 36, 37])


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

    def test_box_is_not_suppressed(self) -> None:
        brief = plan_radio({}, lap=12, live_lap=13, action="BOX")
        self.assertEqual(brief["radio_code"], "box")
        follow = plan_radio(brief, lap=13, live_lap=14, action="BOX")
        self.assertEqual(follow["radio_code"], "box")
        self.assertTrue(follow["speak"])

    def test_track_status_is_not_suppressed(self) -> None:
        from telemetry.race_brief import plan_track_radio
        from telemetry.track_status import TrackEvent

        fuel = plan_radio(
            {},
            lap=3,
            live_lap=4,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": -1.0},
        )
        for kind, phase in (("sc_deployed", "sc"), ("vsc_deployed", "vsc"), ("red_flag", "red")):
            brief = plan_track_radio(fuel, TrackEvent(kind, phase, lap=4, session_time=1.0))
            self.assertTrue(brief["speak"], kind)
            self.assertTrue(str(brief["radio_code"]).startswith("track:"), kind)

    def test_talkback_rows_are_not_deduped(self) -> None:
        from telemetry.radio_repeat import call_is_new

        memory = {
            "topics": {
                "talkback": {"armed": True, "lap": 4, "token": "same"},
                "talkback_ack": {"armed": True, "lap": 4, "token": "same"},
            }
        }
        for code in ("talkback", "talkback_ack"):
            hit = {"score": 1, "code": code, "suppressed": True, "token": "same"}
            self.assertTrue(call_is_new(hit, memory, 4, mode_gap=3, modes=frozenset()))
        track = {"score": 1, "code": "track:sc_deployed", "suppressed": True}
        self.assertTrue(call_is_new(track, memory, 4, mode_gap=3, modes=frozenset()))

    def test_feed_keeps_a_repeated_talkback_and_still_dedups_lap_radio(self) -> None:
        import tempfile
        from pathlib import Path

        from telemetry.live_message_feed import publish_live_message, read_live_messages

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "messages.json"
            for event_id in ("evt_talk_1", "evt_talk_2"):
                publish_live_message(
                    lap_number=4,
                    text="He's two seconds back.",
                    kind="talkback",
                    source="automatic",
                    event_id=event_id,
                    path=path,
                )
            for event_id in ("evt_ack_1", "evt_ack_2"):
                publish_live_message(
                    lap_number=4,
                    text="Copy, give me a second.",
                    kind="talkback_ack",
                    source="automatic",
                    event_id=event_id,
                    path=path,
                )
            publish_live_message(
                lap_number=4,
                text="Stay out.",
                kind="lap_radio",
                source="automatic",
                event_id="evt_lap_1",
                path=path,
            )
            publish_live_message(
                lap_number=4,
                text="Stay out.",
                kind="lap_radio",
                source="automatic",
                event_id="evt_lap_2",
                path=path,
            )
            messages = read_live_messages(path)["messages"]
        kinds = [item.get("kind") for item in messages]
        self.assertEqual(kinds.count("talkback"), 2)
        self.assertEqual(kinds.count("talkback_ack"), 2)
        self.assertEqual(kinds.count("lap_radio"), 1)

    def test_separate_track_events_are_kept_and_the_same_event_drops(self) -> None:
        import tempfile
        from pathlib import Path

        from telemetry.live_message_feed import publish_live_message, read_live_messages

        line = "Safety car deployed. Stand by."
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "messages.json"
            for event_id in ("evt_sc_1", "evt_vsc_1"):
                publish_live_message(
                    lap_number=4,
                    text=line,
                    kind="track",
                    action="SC",
                    source="automatic",
                    event_id=event_id,
                    path=path,
                )
            publish_live_message(
                lap_number=4,
                text=line,
                kind="track",
                action="SC",
                source="automatic",
                event_id="evt_sc_1",
                path=path,
            )
            messages = read_live_messages(path)["messages"]
        tracks = [item for item in messages if item.get("kind") == "track"]
        self.assertEqual([item.get("event_id") for item in tracks], ["evt_sc_1", "evt_vsc_1"])

    def test_first_fuel_critical_is_not_suppressed(self) -> None:
        brief = plan_radio(
            {},
            lap=1,
            live_lap=2,
            action="STAY_OUT",
            forecast={"available": True, "fuel_margin_laps": -0.2},
        )
        self.assertEqual(brief["radio_code"], "fuel_critical")
        self.assertTrue(brief["speak"])


if __name__ == "__main__":
    unittest.main()