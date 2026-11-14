"""Package C: pre-race intro and proactive policy."""
from __future__ import annotations

import unittest

from telemetry.engineer_v2.contract import (
    AUDIO_RECORDED,
    PRIORITY_COMMENTARY,
    PRIORITY_CONVERSATION,
    PRIORITY_CRITICAL,
    CarRef,
    Dialogue,
    Fact,
    RaceFacts,
    SpokenFact,
    Utterance,
)
from telemetry.engineer_v2.intro import IntroState, PreRaceIntro
from telemetry.engineer_v2.policy import decide, note_policy_spoken
from telemetry.session_lifecycle import IDLE, LIVE_CONFIRMED, PRE_RACE_PROVISIONAL


class IntroTests(unittest.TestCase):
    def setUp(self) -> None:
        self.intro = PreRaceIntro()
        self.state = IntroState()

    def test_generic_intro_when_no_context(self) -> None:
        facts = RaceFacts(lifecycle_phase=IDLE)
        line = self.intro.maybe_intro(facts, self.state)
        self.assertIsNotNone(line)
        assert line is not None
        self.assertEqual(line.text, "Alright mate, let's go win this race.")
        self.assertEqual(line.priority, PRIORITY_CONVERSATION)
        again = self.intro.maybe_intro(facts, self.state)
        self.assertIsNone(again)

    def test_manual_circuit_without_weather_or_grid(self) -> None:
        facts = RaceFacts(
            lifecycle_phase=PRE_RACE_PROVISIONAL,
            track_id=5,
            track_name="Catalunya",
        )
        line = self.intro.maybe_intro(facts, self.state)
        self.assertIsNotNone(line)
        assert line is not None
        self.assertIn("Catalunya", line.text)
        self.assertIn("not confirmed by telemetry", line.text)
        self.assertNotIn("weather", line.text.lower())
        self.assertNotIn("grid", line.text.lower())

    def test_verified_intro_uses_allowed_facts_only(self) -> None:
        facts = RaceFacts(
            lifecycle_phase=LIVE_CONFIRMED,
            bound_to_session=True,
            session_uid="race-1",
            track_name="Catalunya",
            intro_allowed_facts=("track_name", "total_laps", "position", "weather", "phase5_plan"),
            total_laps=Fact(66, "observed_udp", fresh=True, unit="laps"),
            position=Fact(6, "observed_udp", fresh=True, unit="position"),
            weather=Fact("Dry", "observed_udp", fresh=True),
            action="STAY_OUT",
            decision_fresh=True,
        )
        line = self.intro.maybe_intro(facts, self.state)
        self.assertIsNotNone(line)
        assert line is not None
        self.assertIn("Catalunya", line.text)
        self.assertIn("66 laps", line.text)
        self.assertIn("P6", line.text)
        self.assertIn("dry", line.text.lower())
        self.assertIn("stay out", line.text.lower())

    def test_no_intro_mid_race_or_while_ptt(self) -> None:
        facts = RaceFacts(
            lifecycle_phase=LIVE_CONFIRMED,
            session_uid="race-2",
            live_lap=Fact(3, "observed_udp", fresh=True, unit="laps"),
        )
        self.assertIsNone(self.intro.maybe_intro(facts, self.state))
        pre = RaceFacts(lifecycle_phase=IDLE)
        self.assertIsNone(self.intro.maybe_intro(pre, self.state, ptt_down=True))
        self.state.critical_event_seen = True
        self.assertIsNone(self.intro.maybe_intro(RaceFacts(lifecycle_phase=IDLE), self.state))


class PolicyTests(unittest.TestCase):
    def _facts(
        self,
        *,
        gap_ahead: float | None = None,
        gap_behind: float | None = None,
        sc: str | None = None,
        session_uid: str = "s1",
    ) -> RaceFacts:
        ga = None if gap_ahead is None else Fact(gap_ahead, "observed_udp", fresh=True, unit="s")
        gb = None if gap_behind is None else Fact(gap_behind, "observed_udp", fresh=True, unit="s")
        safety = None if sc is None else Fact(sc, "observed_udp", fresh=True)
        return RaceFacts(
            session_uid=session_uid,
            lifecycle_phase=LIVE_CONFIRMED,
            bound_to_session=True,
            live_lap=Fact(5, "observed_udp", fresh=True, unit="laps"),
            gap_ahead_s=ga,
            gap_behind_s=gb,
            safety_car=safety,
            position=Fact(4, "observed_udp", fresh=True, unit="position"),
        )

    def test_battle_few_tenths_stays_silent(self) -> None:
        prev = self._facts(gap_ahead=1.0)
        now = self._facts(gap_ahead=0.8)
        dialogue = Dialogue()
        lines = decide(prev, now, dialogue, False)
        gap_lines = [line for line in lines if line.topic == "gap_ahead"]
        self.assertEqual(gap_lines, [])

    def test_gap_crossing_reported_once(self) -> None:
        prev = self._facts(gap_ahead=2.5)
        now = self._facts(gap_ahead=1.5)
        dialogue = Dialogue()
        first = decide(prev, now, dialogue, False)
        self.assertEqual(len(first), 1)
        self.assertIn("1.5", first[0].text)
        note_policy_spoken(dialogue, first[0], values={"gap_ahead_s": 1.5})
        again = decide(prev, now, dialogue, False)
        gap_lines = [line for line in again if line.topic == "gap_ahead"]
        self.assertEqual(gap_lines, [])

    def test_safety_car_emitted_during_ptt_and_battle(self) -> None:
        prev = self._facts()
        now = self._facts(sc="safety_car")
        lines = decide(prev, now, Dialogue(), ptt_down=True)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].priority, PRIORITY_CRITICAL)
        self.assertEqual(lines[0].audio, AUDIO_RECORDED)
        battle = {"ahead": True, "behind": False, "position": 4}
        lines_battle = decide(prev, now, Dialogue(), ptt_down=False, battle_state=battle)
        self.assertEqual(len(lines_battle), 1)

    def test_no_repeat_same_topic_value(self) -> None:
        dialogue = Dialogue()
        dialogue.note_spoken(
            "gap_ahead",
            facts=(SpokenFact("gap_ahead_s", 1.5),),
            text="Gap ahead is 1.5 seconds.",
        )
        prev = self._facts(gap_ahead=2.5)
        now = self._facts(gap_ahead=1.5)
        lines = decide(prev, now, dialogue, False)
        self.assertEqual(lines, [])

    def test_same_sc_state_not_replayed_each_tick(self) -> None:
        prev = self._facts()
        now = self._facts(sc="safety_car")
        d1 = Dialogue()
        first = decide(prev, now, d1, False)
        self.assertEqual(len(first), 1)
        d1.note_spoken("safety_car", facts=(SpokenFact("safety_car", "safety_car"),), text=first[0].text)
        later = RaceFacts(
            session_uid="s1",
            safety_car=Fact("safety_car", "observed_udp", fresh=True),
            live_lap=Fact(6, "observed_udp", fresh=True, unit="laps"),
        )
        second = decide(now, later, d1, False)
        self.assertEqual(second, [])

    def test_sc_deploy_clear_redeploy_spoken_each_time(self) -> None:
        dialogue = Dialogue()
        green = self._facts(sc="green")
        deployed = self._facts(sc="safety_car")
        lines = decide(green, deployed, dialogue, False)
        self.assertEqual(len(lines), 1)
        note_policy_spoken(dialogue, lines[0], values={"safety_car": "safety_car"})
        cleared = self._facts(sc="clear")
        ending = decide(deployed, cleared, dialogue, False)
        self.assertEqual(len(ending), 1)
        note_policy_spoken(dialogue, ending[0], values={"safety_car": "clear"})
        again = decide(cleared, deployed, dialogue, False)
        self.assertEqual(len(again), 1)
        self.assertNotEqual(lines[0].logical_key, again[0].logical_key)


if __name__ == "__main__":
    unittest.main()