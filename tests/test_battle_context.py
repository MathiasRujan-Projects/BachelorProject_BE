"""Gap commentary stays quiet in a fight and still speaks when the close is real.

A battle is the game's DRS window (about 1.0 s), an open DRS flag, or a recent
place change at that range. It is entered and left at different gaps. Urgent
calls are not part of that filter. Final-lap and start lines stay one-shot
after a flashback.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.battle_radio import obvious_battle, revalidate  # noqa: E402
from telemetry.phase9_radio import RaceCues  # noqa: E402
from telemetry.race_brief import plan_radio, plan_track_radio, rewind_brief, write_brief  # noqa: E402
from telemetry.radio_importance import confirmed_close_ms, gap_closed_ms, push_gap_sample  # noqa: E402
from telemetry.track_status import TrackEvent  # noqa: E402


def _run(samples: list[dict], **common) -> list[dict]:
    brief: dict = {}
    spoken: list[dict] = []
    for index, sample in enumerate(samples, start=1):
        kwargs = dict(common)
        kwargs.update(sample)
        brief = plan_radio(brief, lap=index, live_lap=index + 1, **kwargs)
        spoken.append(brief)
    return spoken


def _codes(samples: list[dict], **common) -> list[tuple[bool, str]]:
    return [(row["speak"], row["radio_code"]) for row in _run(samples, **common)]


class TrendTests(unittest.TestCase):
    def test_a_steady_close_matches_the_raw_window(self) -> None:
        history: list[dict] = []
        for lap, behind in ((1, 7400), (2, 7200), (3, 7000)):
            history = push_gap_sample(history, lap, None, behind)
        self.assertEqual(gap_closed_ms(history, "behind_ms"), 400)
        self.assertEqual(confirmed_close_ms(history, "behind_ms"), 400)

    def test_one_clear_lap_still_counts(self) -> None:
        history = push_gap_sample([], 1, None, 2500)
        history = push_gap_sample(history, 2, None, 1500)
        self.assertEqual(confirmed_close_ms(history, "behind_ms"), 1000)

    def test_wobble_and_a_reversed_spike_are_not_a_close(self) -> None:
        wobble: list[dict] = []
        for lap, behind in ((1, 2000), (2, 1920), (3, 1840), (4, 1760), (5, 1680)):
            wobble = push_gap_sample(wobble, lap, None, behind)
        self.assertEqual(confirmed_close_ms(wobble, "behind_ms"), 0)
        self.assertGreater(gap_closed_ms(wobble, "behind_ms") or 0, 200)

        spike: list[dict] = []
        for lap, behind in ((1, 2500), (2, 1500), (3, 2500)):
            spike = push_gap_sample(spike, lap, None, behind)
        self.assertEqual(confirmed_close_ms(spike, "behind_ms"), 0)

    def test_two_small_steps_in_the_same_direction_count(self) -> None:
        history: list[dict] = []
        for lap, behind in ((1, 3000), (2, 2850), (3, 2700)):
            history = push_gap_sample(history, lap, None, behind)
        self.assertEqual(confirmed_close_ms(history, "behind_ms"), 300)


class BattleRadioTests(unittest.TestCase):
    def test_closing_from_two_and_a_half_to_one_and_a_half_can_speak(self) -> None:
        rows = _run(
            [{"gap_behind_ms": 2500}, {"gap_behind_ms": 1500}],
            action="STAY_OUT",
        )
        self.assertFalse(rows[0]["speak"])
        self.assertTrue(rows[1]["speak"])
        self.assertEqual(rows[1]["radio_code"], "behind_close")
        self.assertFalse(rows[1]["battle"]["behind"])
        self.assertIn("1.5", rows[1]["radio_line"])

    def test_defending_inside_four_tenths_is_silent(self) -> None:
        rows = _run(
            [{"gap_behind_ms": 400}, {"gap_behind_ms": 300}],
            action="DEFEND",
        )
        self.assertEqual([row["speak"] for row in rows], [False, False])
        self.assertTrue(all(row["battle"]["behind"] for row in rows))
        self.assertTrue(all(row["radio_code"] != "defend" for row in rows))
        self.assertNotIn("behind_close", [row["radio_code"] for row in rows])

    def test_half_second_gap_ahead_is_a_fight_and_the_window_still_speaks(self) -> None:
        """Austria lap 3, without the lap log. 0.5 s ahead is not narrated.

        That closing line used to take the radio. The pit window behind it
        is still said, on the fight lap, and is not repeated next lap.
        """
        strategy = {
            "available": True,
            "pit_window": {"first_lap": 6, "last_lap": 8, "laps": [6, 7, 8]},
            "target_lap": 7,
            "recommended_tyre": "softs",
            "call_reason": "in_or_before_window",
            "call": "STAY_OUT",
        }
        brief = plan_radio({}, lap=2, live_lap=3, action="MANAGE_TYRES", position=3, gap_ahead_ms=1600)
        self.assertTrue(brief["speak"])
        self.assertEqual(brief["radio_code"], "manage_tyres")
        fight = plan_radio(
            brief,
            lap=3,
            live_lap=4,
            action="STAY_OUT",
            position=3,
            gap_ahead_ms=500,
            strategy=strategy,
        )
        self.assertTrue(fight["battle"]["ahead"])
        self.assertTrue(fight["speak"])
        self.assertEqual(fight["radio_code"], "pit_window:approaching")
        self.assertIn("Opens lap 6", fight["radio_line"])
        self.assertNotIn("0.5", fight["radio_line"])
        self.assertNotEqual(fight["radio_code"], "ahead_close")
        held = plan_radio(
            fight,
            lap=4,
            live_lap=5,
            action="STAY_OUT",
            position=3,
            gap_ahead_ms=500,
            strategy=strategy,
        )
        self.assertFalse(held["speak"])
        self.assertNotIn("0.5 seconds", held["radio_line"])

    def test_following_and_attacking_inside_the_fight_are_silent(self) -> None:
        rows = _run(
            [
                {"gap_ahead_ms": 800, "position": 4},
                {"gap_ahead_ms": 500, "position": 4, "action": "ATTACK"},
                {"gap_ahead_ms": 350, "position": 4},
            ],
            action="STAY_OUT",
        )
        self.assertEqual([row["speak"] for row in rows], [False, False, False])
        self.assertTrue(all(row["battle"]["ahead"] for row in rows))
        self.assertNotIn("ahead_close", [row["radio_code"] for row in rows])
        self.assertNotEqual(rows[1]["radio_code"], "attack")

    def test_an_attack_outside_the_fight_still_speaks(self) -> None:
        row = plan_radio({}, lap=3, live_lap=4, action="ATTACK", position=4, gap_ahead_ms=1300)
        self.assertTrue(row["speak"])
        self.assertEqual(row["radio_code"], "attack")
        self.assertFalse(row["battle"]["ahead"])

    def test_open_drs_makes_the_car_ahead_a_fight(self) -> None:
        row = plan_radio(
            {},
            lap=3,
            live_lap=4,
            action="ATTACK",
            position=4,
            gap_ahead_ms=1300,
            drs_ahead=True,
        )
        self.assertTrue(row["battle"]["ahead"])
        self.assertFalse(row["speak"])
        self.assertNotEqual(row["radio_code"], "attack")

    def test_overtake_then_the_car_behind_is_not_narrated(self) -> None:
        rows = _run(
            [
                {"position": 6, "gap_ahead_ms": 600, "gap_behind_ms": 3000},
                {"position": 5, "gap_ahead_ms": 2200, "gap_behind_ms": 450, "action": "DEFEND"},
            ],
            action="STAY_OUT",
        )
        self.assertTrue(rows[0]["battle"]["ahead"])
        self.assertFalse(rows[0]["battle"]["behind"])
        self.assertTrue(rows[1]["battle"]["behind"])
        self.assertFalse(rows[1]["battle"]["ahead"])
        self.assertFalse(rows[1]["speak"])
        self.assertNotEqual(rows[1]["radio_code"], "defend")

    def test_a_place_lost_at_drs_range_is_a_fight_ahead(self) -> None:
        alone = plan_radio({}, lap=5, live_lap=6, action="ATTACK", position=8, gap_ahead_ms=1200)
        self.assertTrue(alone["speak"])
        self.assertFalse(alone["battle"]["ahead"])
        before = plan_radio({}, lap=4, live_lap=5, action="STAY_OUT", position=7, gap_ahead_ms=2000)
        lost = plan_radio(before, lap=5, live_lap=6, action="ATTACK", position=8, gap_ahead_ms=1200)
        self.assertTrue(lost["battle"]["ahead"])
        self.assertFalse(lost["speak"])
        # A multi-place jump (a stop) with the same gap is not a wheel-to-wheel fight.
        pit = plan_radio(before, lap=5, live_lap=6, action="ATTACK", position=12, gap_ahead_ms=1200)
        self.assertFalse(pit["battle"]["ahead"])
        self.assertTrue(pit["speak"])
        self.assertEqual(pit["radio_code"], "attack")

    def test_hysteresis_holds_through_one_point_two_and_releases_at_one_point_eight(self) -> None:
        entered = plan_radio({}, lap=1, live_lap=2, action="STAY_OUT", gap_behind_ms=800)
        self.assertTrue(entered["battle"]["behind"])
        self.assertFalse(entered["speak"])
        held = plan_radio(entered, lap=2, live_lap=3, action="DEFEND", gap_behind_ms=1200)
        self.assertTrue(held["battle"]["behind"])
        self.assertFalse(held["speak"])
        # Same gap, no fight yet: the defend call is new information.
        fresh = plan_radio({}, lap=1, live_lap=2, action="DEFEND", gap_behind_ms=1200)
        self.assertFalse(fresh["battle"]["behind"])
        self.assertTrue(fresh["speak"])
        self.assertEqual(fresh["radio_code"], "defend")
        released = plan_radio(held, lap=3, live_lap=4, action="DEFEND", gap_behind_ms=1800)
        self.assertFalse(released["battle"]["behind"])
        self.assertTrue(released["speak"])
        self.assertEqual(released["radio_code"], "defend")

    def test_noise_around_two_seconds_does_not_speak(self) -> None:
        codes = _codes(
            [{"gap_behind_ms": gap} for gap in (2000, 1850, 2050, 1900, 2000)],
            action="STAY_OUT",
        )
        self.assertTrue(all(code != "behind_close" for _speak, code in codes))
        self.assertTrue(all(not speak for speak, _code in codes))

    def test_a_tenth_per_lap_of_wobble_is_not_a_closing_car(self) -> None:
        codes = _codes(
            [{"gap_behind_ms": gap} for gap in (2000, 1920, 1840, 1760, 1680)],
            action="STAY_OUT",
        )
        self.assertNotIn("behind_close", [code for _speak, code in codes])

    def test_tighter_bands_stay_quiet_for_the_whole_fight(self) -> None:
        rows = _run(
            [
                {"gap_behind_ms": 3200},
                {"gap_behind_ms": 2800},
                {"gap_behind_ms": 900},
                {"gap_behind_ms": 600},
                {"gap_behind_ms": 400},
            ],
            action="STAY_OUT",
        )
        self.assertTrue(rows[1]["speak"])
        self.assertEqual(rows[1]["radio_code"], "behind_close")
        # The 0.8 s band is not stored, so leaving the fight can still be news.
        self.assertEqual(rows[-1]["radio_memory"]["topics"]["behind_close"]["token"], "3.5")
        self.assertTrue(rows[-1]["radio_memory"]["topics"]["behind_close"]["armed"])
        for row in rows[2:]:
            self.assertTrue(row["battle"]["behind"])
            self.assertFalse(row["speak"])
            self.assertTrue(
                any(
                    reason.get("code") == "behind_close" and reason.get("suppressed") == "active_battle"
                    for reason in row["reasons"]
                )
            )

    def test_urgent_calls_still_speak_inside_a_fight(self) -> None:
        box = plan_radio({}, lap=8, live_lap=9, action="BOX", gap_behind_ms=300, gap_ahead_ms=300)
        self.assertTrue(box["speak"])
        self.assertEqual(box["radio_code"], "box")
        self.assertIn("Box, box", box["radio_line"])

        repair = plan_radio(
            {},
            lap=8,
            live_lap=9,
            action="STAY_OUT",
            gap_behind_ms=300,
            repair_reasons=["Front wing 40%"],
        )
        self.assertTrue(repair["speak"])
        self.assertTrue(repair["radio_code"].startswith("repair"))

        fuel = plan_radio(
            {},
            lap=8,
            live_lap=9,
            action="STAY_OUT",
            gap_ahead_ms=400,
            forecast={"available": True, "fuel_margin_laps": -1.0},
        )
        self.assertTrue(fuel["speak"])
        self.assertEqual(fuel["radio_code"], "fuel_critical")

        tyres = plan_radio(
            {},
            lap=8,
            live_lap=9,
            action="STAY_OUT",
            gap_behind_ms=300,
            wear_delta=2.4,
            tyre_age=14,
        )
        self.assertTrue(tyres["speak"])
        self.assertEqual(tyres["radio_code"], "tyres_limit")

        push = plan_radio({}, lap=8, live_lap=9, action="PUSH", gap_behind_ms=400, gap_ahead_ms=400)
        self.assertTrue(push["speak"])
        self.assertEqual(push["radio_code"], "push")

        fighting = plan_radio({}, lap=6, live_lap=7, action="DEFEND", gap_behind_ms=400)
        self.assertFalse(fighting["speak"])
        track = plan_track_radio(
            fighting,
            TrackEvent(kind="sc_deployed", phase="safety_car", lap=7, session_time=400.0),
        )
        self.assertIsNotNone(track)
        assert track is not None
        self.assertTrue(track["speak"])
        self.assertEqual(track["radio_code"], "track:sc_deployed")
        vsc = plan_track_radio(
            fighting,
            TrackEvent(kind="vsc_deployed", phase="vsc", lap=7, session_time=410.0),
        )
        assert vsc is not None
        self.assertEqual(vsc["radio_line"], "Virtual safety car. Stand by.")
        red = plan_track_radio(
            fighting,
            TrackEvent(kind="red_flag", phase="red_flag", lap=7, session_time=420.0),
        )
        assert red is not None
        self.assertEqual(red["radio_line"], "Red flag.")

    def test_a_queued_gap_line_is_dropped_once_the_fight_is_live(self) -> None:
        dropped = revalidate(
            {
                "kind": "lap_radio",
                "action": "STAY_OUT",
                "context": {"radio_code": "behind_close", "position": 8, "gap_behind_ms": 1500},
            },
            {
                "race_state": {"position": 8},
                "cars_progress": [{"position": 9, "delta_to_car_in_front_ms": 400}],
            },
        )
        self.assertFalse(dropped["play"])
        self.assertEqual(dropped["reason"], "active_battle")
        drs = revalidate(
            {
                "kind": "lap_radio",
                "action": "STAY_OUT",
                "context": {"radio_code": "ahead_close", "position": 4, "gap_ahead_ms": 1800},
            },
            {
                "race_state": {"position": 4, "delta_to_car_in_front": 1300},
                "driver_inputs": {"drs": 1},
            },
        )
        self.assertFalse(drs["play"])
        self.assertEqual(drs["reason"], "active_battle")
        # 1.3 s and no DRS is still the closing call, not a fight yet.
        kept = revalidate(
            {
                "kind": "lap_radio",
                "action": "STAY_OUT",
                "context": {"radio_code": "ahead_close", "position": 4, "gap_ahead_ms": 1800},
            },
            {"race_state": {"position": 4, "delta_to_car_in_front": 1300}},
        )
        self.assertTrue(kept["play"])
        box = revalidate(
            {"kind": "lap_radio", "action": "BOX", "context": {"radio_code": "box", "position": 8}},
            {
                "race_state": {"position": 8, "delta_to_car_in_front": 300},
                "cars_progress": [{"position": 9, "delta_to_car_in_front_ms": 300}],
            },
        )
        self.assertTrue(box["play"])
        self.assertEqual(box["reason"], "critical")
        self.assertFalse(obvious_battle("box", 300, 300))
        self.assertTrue(obvious_battle("behind_close", None, 400))
        self.assertFalse(obvious_battle("behind_close", None, 1500))

    def test_flashback_still_hides_one_shots_and_a_box_in_a_fight_returns(self) -> None:
        cues = RaceCues()
        tel = {
            "session_uid": 42,
            "player_car_index": 0,
            "lap": {"current_lap_num": 71},
            "session": {"session_type": 15, "total_laps": 71, "safety_car_status": 0},
            "cars_progress": [{"index": 0, "result_status": 2}],
            "race_state": {"delta_to_car_in_front": 400, "position": 3},
        }
        self.assertEqual(cues.consider(tel).kind, "final")
        cues.consider({**tel, "lap": {"current_lap_num": 70}})
        self.assertIsNone(cues.consider(tel))

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "race_brief.json"
            brief = plan_radio({}, lap=12, live_lap=13, action="BOX", session_uid=99, gap_behind_ms=300)
            self.assertTrue(brief["speak"])
            self.assertEqual(brief["radio_code"], "box")
            write_brief(brief, path)
            rewound = rewind_brief(11, path)
            self.assertIsNone(rewound["battle"])
            again = plan_radio(rewound, lap=12, live_lap=13, action="BOX", session_uid=99, gap_behind_ms=280)
            self.assertTrue(again["speak"])
            self.assertEqual(again["radio_code"], "box")


if __name__ == "__main__":
    unittest.main()
