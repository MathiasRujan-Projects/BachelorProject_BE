"""Hungaroring retest (29 Nov 2026) live-race polish regressions."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telemetry.engineer_v2.arbiter import RadioArbiter
from telemetry.engineer_v2.contract import (
    AUDIO_DYNAMIC,
    PRIORITY_CONVERSATION,
    Utterance,
    make_radio_check_logical_key,
)
from telemetry.formation_hold import REGISTRY, pre_race_start_cue_hold
from telemetry.live_race_engineer import player_in_pit_lane, publish_radio
from telemetry.phase9_radio import RaceCues
from telemetry.userdb import config as userdb_config
from telemetry.voice_talkback.audio_bus import claim_event, finish_event


def _race_tel(*, safety: int = 0, uid: int = 42, **extra: object) -> dict:
    tel = {
        "session_uid": uid,
        "player_car_index": 21,
        "lap": {"current_lap_num": 1},
        "session": {"session_type": 15, "total_laps": 70, "safety_car_status": safety},
        "session_data": {"safety_car_status": safety, "session_type": 15, "total_laps": 70},
        "race_state": {"pit_status": 0, "lap_number": 1},
    }
    tel.update(extra)
    return tel


class PitLaneLapRadioTests(unittest.TestCase):
    def test_player_in_pit_lane_statuses(self) -> None:
        for pit in (1, 2):
            tel = _race_tel()
            tel["race_state"] = {"pit_status": pit}
            self.assertTrue(player_in_pit_lane(tel))
        tel = _race_tel()
        tel["race_state"] = {"pit_status": 0}
        self.assertFalse(player_in_pit_lane(tel))

    def test_publish_skips_brief_and_speech_in_pit_lane(self) -> None:
        radio = {
            "lap": 17,
            "live_lap": 18,
            "action": "STAY_OUT",
            "radio_line": "Understood, staying out. We'll update the strategy.",
            "speak": True,
            "importance": 5,
            "radio_code": "pit_window:stay",
            "strategy": {"call": "STAY_OUT", "call_reason": "window_hysteresis"},
        }
        with (
            mock.patch("telemetry.live_race_engineer.commit_radio") as commit,
            mock.patch("telemetry.live_race_engineer.orchestrate", return_value={"text": radio["radio_line"], "planner": "rules", "clips": []}),
            mock.patch("telemetry.live_race_engineer.publish_live_message"),
        ):
            publish_radio(radio, kind="lap_radio", allow_speak=False, commit_brief=False)
        commit.assert_not_called()


class FormationStartCueTests(unittest.TestCase):
    def setUp(self) -> None:
        REGISTRY.reset()

    def test_green_suppressed_at_live_confirmed_before_formation(self) -> None:
        tel = _race_tel(safety=0)
        tel["session_lifecycle"] = {"phase": "live_confirmed", "bound_to_session": True}
        self.assertTrue(pre_race_start_cue_hold(tel))
        self.assertIsNone(RaceCues().consider(tel))

    def test_green_still_plays_without_lifecycle_block(self) -> None:
        cue = RaceCues().consider(_race_tel(safety=0))
        self.assertIsNotNone(cue)
        self.assertEqual(cue.kind, "green")  # type: ignore[union-attr]


class RadioCheckDedupTests(unittest.TestCase):
    def test_two_radio_checks_both_claim(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            a = make_radio_check_logical_key("evt_a")
            b = make_radio_check_logical_key("evt_b")
            self.assertTrue(claim_event("evt_a", a, "browser", path=path)["granted"])
            finish_event("evt_a", "played", owner="browser", path=path)
            second = claim_event("evt_b", b, "browser", path=path)
            self.assertTrue(second.get("granted"), second.get("reason"))

    def test_arbiter_allows_back_to_back_radio_checks(self) -> None:
        arbiter = RadioArbiter()
        first = Utterance(
            text="Loud and clear.",
            priority=PRIORITY_CONVERSATION,
            audio=AUDIO_DYNAMIC,
            topic="RADIO_CHECK",
            logical_key=make_radio_check_logical_key("turn_1"),
        )
        second = Utterance(
            text="Loud and clear.",
            priority=PRIORITY_CONVERSATION,
            audio=AUDIO_DYNAMIC,
            topic="RADIO_CHECK",
            logical_key=make_radio_check_logical_key("turn_2"),
        )
        self.assertTrue(arbiter.submit(first, duration_s=0.5).granted)
        arbiter.finish(arbiter._active.token_id)  # type: ignore[union-attr]
        dup = arbiter.submit(second, duration_s=0.5)
        self.assertTrue(dup.granted, dup.reason)


class UserdbBuildTagTests(unittest.TestCase):
    def test_resolve_build_tag_env_then_git(self) -> None:
        with mock.patch.dict("os.environ", {"F1_BUILD_TAG": "hungaroring-test"}, clear=False):
            self.assertEqual(userdb_config.resolve_build_tag(), "hungaroring-test")
        with mock.patch.dict("os.environ", {}, clear=True):
            tag = userdb_config.resolve_build_tag()
            self.assertTrue(tag)

    def test_load_settings_includes_build_tag(self) -> None:
        with mock.patch.dict("os.environ", {"F1_BUILD_TAG": "build-test"}, clear=False):
            self.assertEqual(userdb_config.load_settings()["build_tag"], "build-test")


if __name__ == "__main__":
    unittest.main()